"""A recurring "inbox": every receipt photo (or spreadsheet row) dropped in a folder is entered into a web form at most once.

Run it from cron / Windows Task Scheduler / `--every 300`, **one inbox process per folder at a time** (the ledger has no lock).
Every input is fingerprinted (SHA-256 of the file, or of the normalised row) and recorded in a ledger:

* SUBMITTED  the form accepted it and AppPilot verified it; never submitted again.
* PENDING    written *before* the request is sent. If the process dies mid-submission this record stays, and the input is NOT retried
             automatically (the form may already hold it).
* UNCERTAIN  the task ended in any state other than COMPLETED, timed out, or the API could not be reached. Not retried automatically either:
             a person checks the form and removes the ledger entry to retry.
* NEEDS_REVIEW  the extractor was unsure; the reason is recorded and nothing was typed into the form.

Because an uncertain attempt is never silently repeated, the worst case after a crash or timeout is a human check, not a duplicate claim.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from apppilot.documents.ocr import OcrEngine
from apppilot.documents.receipt import ReceiptFields, _parse_date, categorize, parse

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
CATEGORIES = ["Meals", "Travel", "Supplies", "Other"]
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT", "VERIFICATION_FAILED", "NEEDS_INTERVENTION", "WAITING_FOR_INPUT", "WAITING_FOR_APPROVAL"}
BLOCKING = {"SUBMITTED", "PENDING", "UNCERTAIN"}  # a content match with one of these must never be submitted again
AMOUNT = re.compile(r"^\d{1,7}(\.\d{1,2})?$")
THOUSANDS = re.compile(r"^\d{1,3}(,\d{3})+(\.\d{1,2})?$")


class Ledger:
    """Tiny JSON file: fingerprint -> {status, source, ...}. Written (and fsynced) after every change."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def status(self, fp: str) -> str | None:
        s = self.data.get(fp, {}).get("status")
        return str(s) if s else None

    def settled(self, fp: str) -> bool:
        """Nothing to read again: submitted, unfinished, or parked for a person. A changed file has a new fingerprint;
        removing the ledger entry makes the same file be read again."""
        st = self.status(fp)
        return st in BLOCKING or (st == "NEEDS_REVIEW" and not self.data[fp].get("retry"))

    def done(self, fp: str) -> bool:
        return self.status(fp) == "SUBMITTED"

    def submitted_content(self, inputs: dict[str, str]) -> str | None:
        """Source of an earlier SUBMITTED / PENDING / UNCERTAIN entry with the same merchant, date and amount
        (a re-photographed receipt has new bytes; an unfinished attempt may already be in the form)."""
        key = _content_key(inputs)
        for rec in self.data.values():
            if rec.get("status") in BLOCKING and rec.get("inputs") and _content_key(rec["inputs"]) == key:
                return str(rec.get("source"))
        return None

    def put(self, fp: str, **rec: Any) -> None:
        self.data[fp] = {**self.data.get(fp, {}), **rec}
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(self.data, indent=1))
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(self.path)


def _content_key(i: dict[str, str]) -> tuple[str, str, str]:
    try:
        amount = f"{float(i['amount']):.2f}"
    except (ValueError, KeyError):
        amount = str(i.get("amount"))
    return (re.sub(r"[^a-z0-9]", "", str(i.get("merchant", "")).lower()), str(i.get("date")), amount)


@dataclass
class Item:
    fingerprint: str
    source: str
    fields: ReceiptFields | None = None
    inputs: dict[str, str] | None = None
    review: list[str] | None = None
    category_source: str = "rule"
    skipped: bool = False
    retry: bool = False  # parked for a reason outside the file (no OCR installed), so look again next time


def fingerprint_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _csv_items(p: Path, categorizer: Callable[[str, str], str | None] | None, skip: Callable[[str], bool] | None) -> list[Item]:
    out: list[Item] = []
    seen: dict[str, int] = {}
    with p.open(newline="", encoding="utf-8-sig") as fh:  # utf-8-sig: Excel writes a BOM that would corrupt the first header
        for n, row in enumerate(csv.DictReader(fh), start=2):
            norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
            canon = json.dumps(norm, sort_keys=True)
            seen[canon] = seen.get(canon, 0) + 1  # two identical rows are two rows: the 2nd is parked as a possible duplicate, never lost
            fp = hashlib.sha256(f"{canon}#{seen[canon]}".encode()).hexdigest()
            src = f"{p.name}:row{n}"
            if skip and skip(fp):
                out.append(Item(fp, src, skipped=True))
                continue
            problems: list[str] = []
            missing = [k for k in ("merchant", "date", "amount") if not norm.get(k)]
            if missing:
                problems.append(f"missing column value: {', '.join(missing)}")
            amount = norm.get("amount", "").replace("$", "").strip()
            if THOUSANDS.match(amount):  # "1,250.00" only; a decimal comma such as "12,50" goes to a person
                amount = amount.replace(",", "")
            if norm.get("amount") and not (AMOUNT.match(amount) and float(amount) > 0):
                problems.append(f"amount '{norm['amount']}' is not a positive number")
            iso, note = _parse_date(norm["date"]) if norm.get("date") else (None, "")
            if norm.get("date") and not iso:
                problems.append(f"date '{norm['date']}': {note}")
            cat = norm.get("category", "")
            matched = next((c for c in CATEGORIES if c.lower() == cat.lower()), None) if cat else None
            if cat and not matched:
                problems.append(f"unknown category '{cat}' (form offers {', '.join(CATEGORIES)})")
            if problems:
                out.append(Item(fp, src, review=problems))
                continue
            source = "csv"
            if not matched:
                matched, conf = categorize(norm["merchant"])
                source = "rule"
                if conf < 0.5 and categorizer:  # the rules do not know this merchant: only now is Moss asked
                    sug = categorizer(norm["merchant"], "")
                    if sug in CATEGORIES:
                        matched, source = sug, "moss"
            out.append(Item(fp, src, inputs={"merchant": norm["merchant"], "date": str(iso), "amount": f"{float(amount):.2f}", "category": str(matched)},
                            category_source=source))
    return out


def items_from_folder(folder: Path, engine: OcrEngine | None, categorizer: Callable[[str, str], str | None] | None = None,
                      skip: Callable[[str], bool] | None = None) -> list[Item]:
    """`skip(fingerprint)` lets the caller avoid OCR and Moss calls for inputs it has already handled."""
    out: list[Item] = []
    for p in sorted(folder.iterdir()):
        if p.name.startswith(".") or not p.is_file():
            continue
        ext = p.suffix.lower()
        try:
            if ext in IMAGE_EXT:
                fp = fingerprint_file(p)
                if skip and skip(fp):
                    out.append(Item(fp, p.name, skipped=True))
                    continue
                if engine is None:
                    out.append(Item(fp, p.name, review=["OCR is not installed (uv sync --extra ocr)"], retry=True))
                    continue
                f = parse(engine.read(p))
                if f.needs_review:
                    out.append(Item(fp, p.name, fields=f, review=f.review_reasons))
                    continue
                inputs, source = f.inputs(), "rule"
                if categorizer and f.category.confidence < 0.5:  # rules did not recognise the merchant
                    suggestion = categorizer(inputs["merchant"], "")
                    if suggestion in CATEGORIES and suggestion != inputs["category"]:
                        inputs["category"], f.category.note, source = suggestion, "suggested by Moss Inference", "moss"
                out.append(Item(fp, p.name, fields=f, inputs=inputs, category_source=source))
            elif ext == ".csv":
                out.extend(_csv_items(p, categorizer, skip))
            else:
                out.append(Item(hashlib.sha256(f"unsupported:{p.name}".encode()).hexdigest(), p.name,
                                review=[f"unsupported file type '{ext}' (use PNG/JPG photos or a CSV)"]))
        except Exception as e:  # noqa: BLE001 - one unreadable file must never stop the rest of the inbox
            out.append(Item(hashlib.sha256(f"error:{p.name}".encode()).hexdigest(), p.name, review=[f"could not process: {type(e).__name__}: {str(e)[:100]}"]))
    return out


def submit(api: str, inputs: dict[str, str], *, timeout_s: int = 180, headers: dict[str, str] | None = None) -> dict[str, Any]:
    """One natural-language request through the real API: skill matching, deterministic execution, independent verification."""
    text = (f"Submit expense claim for {inputs['merchant']} dated {inputs['date']} for {inputs['amount']} dollars, category {inputs['category']}")
    r = httpx.post(f"{api}/api/v1/tasks", json={"request": text, "inputs": inputs}, headers=headers or {}, timeout=60)
    r.raise_for_status()
    tid = r.json()["id"]
    end = time.monotonic() + timeout_s
    d: dict[str, Any] = {"id": tid}
    while time.monotonic() < end:
        d = httpx.get(f"{api}/api/v1/tasks/{tid}", headers=headers or {}, timeout=30).json()
        if d.get("state") in TERMINAL:
            break
        time.sleep(0.5)
    return d


def run_once(folder: Path, ledger: Ledger, api: str, engine: OcrEngine | None, *, dry_run: bool = False,
             categorizer: Callable[[str, str], str | None] | None = None, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
    report: list[dict[str, Any]] = []
    for it in items_from_folder(folder, engine, categorizer, skip=ledger.settled):
        st = ledger.status(it.fingerprint)
        if it.skipped and st == "NEEDS_REVIEW":
            report.append({"source": it.source, "result": "NEEDS_REVIEW", "reasons": ledger.data[it.fingerprint].get("reasons", [])})
            continue
        if st == "SUBMITTED":
            report.append({"source": it.source, "result": "SKIPPED_ALREADY_SUBMITTED"})
            continue
        if st in ("PENDING", "UNCERTAIN"):
            prev = ledger.data[it.fingerprint]
            reasons = [f"an earlier attempt did not finish cleanly (status {st}, task state {prev.get('state')}); check the form, "
                       f"then remove this entry from {ledger.path.name} to retry"]
            report.append({"source": it.source, "result": "NEEDS_REVIEW", "reasons": reasons})
            continue
        if it.review:
            ledger.put(it.fingerprint, status="NEEDS_REVIEW", source=it.source, reasons=it.review, retry=it.retry)
            report.append({"source": it.source, "result": "NEEDS_REVIEW", "reasons": it.review})
            continue
        assert it.inputs is not None
        dup = ledger.submitted_content(it.inputs)
        if dup:
            reasons = [f"possible duplicate of {dup} (same merchant, date and amount)"]
            ledger.put(it.fingerprint, status="NEEDS_REVIEW", source=it.source, reasons=reasons)
            report.append({"source": it.source, "result": "NEEDS_REVIEW", "reasons": reasons})
            continue
        if dry_run:
            report.append({"source": it.source, "result": "WOULD_SUBMIT", "inputs": it.inputs, "category_source": it.category_source})
            continue
        ledger.put(it.fingerprint, status="PENDING", source=it.source, inputs=it.inputs, category_source=it.category_source)
        try:
            t = submit(api, it.inputs, headers=headers)
        except Exception as e:  # noqa: BLE001 - the request may or may not have reached the form: mark uncertain, never retry blindly
            ledger.put(it.fingerprint, status="UNCERTAIN", state=f"{type(e).__name__}: {str(e)[:80]}")
            report.append({"source": it.source, "result": "UNCERTAIN", "state": f"{type(e).__name__}", "inputs": it.inputs})
            continue
        ok = t.get("state") == "COMPLETED"
        ledger.put(it.fingerprint, status="SUBMITTED" if ok else "UNCERTAIN", task_id=t.get("id"), state=t.get("state"))
        report.append({"source": it.source, "result": "SUBMITTED" if ok else "UNCERTAIN", "state": t.get("state"), "inputs": it.inputs,
                       "category_source": it.category_source, "task_id": t.get("id")})
    return report
