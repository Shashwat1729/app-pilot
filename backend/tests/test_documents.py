"""Document intake: receipt parsing, the recurring inbox (ledger, duplicates, review parking, CSV) and the expense-form demo journey."""
import asyncio
from pathlib import Path

import httpx
import pytest
from test_api import srv  # noqa: F401  (fixture: a real backend on a free port)

from apppilot.documents import inbox
from apppilot.documents.inbox import Ledger, run_once
from apppilot.documents.ocr import OcrLine
from apppilot.documents.receipt import categorize, parse


def L(text: str, y: float, x: float = 10, conf: float = 0.97, angle: float = 0.0) -> OcrLine:
    return OcrLine(text=text, confidence=conf, y=y, x=x, angle=angle)


def receipt(date: str = "Date: 2026-10-02", total: str = "$35.68", sub: str = "33.04", tax: str = "2.64") -> list[OcrLine]:
    return [L("BLUE BOTTLE CAFE", 10), L(date, 40), L("Latte", 70), L("5.80", 70, 300), L("Subtotal", 100), L(sub, 100, 300),
            L("Tax 8%", 120), L(tax, 120, 300), L("TOTAL", 140), L(total, 140, 300)]


def test_parse_clean_receipt() -> None:
    f = parse(receipt())
    assert (f.merchant.value, f.date.value, f.total.value, f.category.value) == ("Blue Bottle Cafe", "2026-10-02", 35.68, "Meals")
    assert not f.needs_review and f.inputs()["amount"] == "35.68"


def test_ambiguous_numeric_date_is_not_guessed() -> None:
    f = parse(receipt(date="Date: 03/04/2026"))
    assert f.needs_review and f.date.value is None and "ambiguous" in f.review_reasons[0]
    assert parse(receipt(date="Date: 09/14/2026")).date.value == "2026-09-14"  # day > 12 is unambiguous


def test_total_that_disagrees_with_subtotal_plus_tax_goes_to_review() -> None:
    f = parse(receipt(total="$99.99"))
    assert f.needs_review and any("does not equal" in r for r in f.review_reasons)


def test_total_smaller_than_another_amount_is_a_misread() -> None:
    lines = receipt(sub="33.04", tax="2.64")
    lines = [ln if ln.text != "$35.68" else L("4.78", 140, 300) for ln in lines]
    f = parse(lines)
    assert f.needs_review


def test_tilted_page_rows_are_regrouped() -> None:
    import math

    t = math.radians(3)
    lines = [L(ln.text, ln.y + ln.x * math.tan(t), ln.x, angle=t) for ln in receipt()]
    f = parse(lines)
    assert f.total.value == 35.68 and not f.needs_review


def test_ocr_zero_for_letter_o_in_month() -> None:
    assert parse(receipt(date="Date:70ct 2026")).date.value == "2026-10-07"


def test_low_confidence_total_is_parked() -> None:
    lines = [ln if ln.text != "$35.68" else L("$35.68", 140, 300, conf=0.5) for ln in receipt()]
    assert any("low OCR confidence" in r for r in parse(lines).review_reasons)


def test_categorize_prefers_merchant_over_items() -> None:
    assert categorize("Metro Transit", "Latte")[0] == "Travel"
    assert categorize("Corner Pharmacy", "")[0] == "Other"


def test_generic_header_is_not_the_merchant_and_foreign_currency_is_parked() -> None:
    f = parse([L("WELCOME", -30), *receipt()])
    assert f.merchant.value == "Blue Bottle Cafe" and not f.needs_review
    eur = parse([L("BLUE BOTTLE CAFE", 10), L("Date: 2026-10-02", 40), L("TOTAL EUR", 140), L("35,68", 140, 300)])
    assert any("non-USD" in r for r in eur.review_reasons)
    assert any("not a positive" in r for r in parse(receipt(total="$0.00", sub="0.00", tax="0.00")).review_reasons)


class FakeEngine:
    name = "fake"

    def __init__(self, by_file: dict[str, list[OcrLine]]) -> None:
        self.by_file = by_file

    def read(self, image: Path) -> list[OcrLine]:
        return self.by_file[image.name]


def test_inbox_submits_once_parks_uncertain_and_catches_duplicates(tmp_path, monkeypatch) -> None:
    (tmp_path / "a.png").write_bytes(b"A")
    (tmp_path / "b.png").write_bytes(b"B")  # same content as a.png, different bytes (re-photographed)
    (tmp_path / "c.png").write_bytes(b"C")
    eng = FakeEngine({"a.png": receipt(), "b.png": receipt(), "c.png": receipt(date="Date: 03/04/2026")})
    sent: list[dict] = []
    monkeypatch.setattr(inbox, "submit", lambda api, i, **k: sent.append(i) or {"state": "COMPLETED", "id": "t1"})
    led = Ledger(tmp_path / ".ledger.json")
    first = {r["source"]: r["result"] for r in run_once(tmp_path, led, "http://x", eng)}
    assert first == {"a.png": "SUBMITTED", "b.png": "NEEDS_REVIEW", "c.png": "NEEDS_REVIEW"} and len(sent) == 1
    again = {r["source"]: r["result"] for r in run_once(tmp_path, Ledger(tmp_path / ".ledger.json"), "http://x", eng)}  # ledger reloaded from disk
    assert again["a.png"] == "SKIPPED_ALREADY_SUBMITTED" and len(sent) == 1


def test_unfinished_submission_is_never_retried_automatically(tmp_path, monkeypatch) -> None:
    (tmp_path / "a.png").write_bytes(b"A")
    eng = FakeEngine({"a.png": receipt()})
    calls: list[int] = []
    monkeypatch.setattr(inbox, "submit", lambda *a, **k: calls.append(1) or {"state": "VERIFICATION_FAILED", "id": "t"})
    led = Ledger(tmp_path / ".l.json")
    assert run_once(tmp_path, led, "http://x", eng)[0]["result"] == "UNCERTAIN"
    again = run_once(tmp_path, Ledger(tmp_path / ".l.json"), "http://x", eng)[0]
    assert again["result"] == "NEEDS_REVIEW" and "check the form" in again["reasons"][0] and len(calls) == 1  # the form may already hold it


def test_crash_between_request_and_record_leaves_pending_and_blocks_retry(tmp_path, monkeypatch) -> None:
    (tmp_path / "a.png").write_bytes(b"A")
    eng = FakeEngine({"a.png": receipt()})

    def boom(*a, **k):
        raise httpx.ReadTimeout("backend went away after accepting the request")
    monkeypatch.setattr(inbox, "submit", boom)
    assert run_once(tmp_path, Ledger(tmp_path / ".l.json"), "http://x", eng)[0]["result"] == "UNCERTAIN"
    monkeypatch.setattr(inbox, "submit", lambda *a, **k: pytest.fail("must not resubmit"))
    assert run_once(tmp_path, Ledger(tmp_path / ".l.json"), "http://x", eng)[0]["result"] == "NEEDS_REVIEW"
    led = Ledger(tmp_path / ".l2.json")  # a PENDING record left by a killed process blocks a re-photographed copy too
    led.put("x", status="PENDING", source="old.png", inputs={"merchant": "Blue Bottle Cafe", "date": "2026-10-02", "amount": "35.68", "category": "Meals"})
    assert led.submitted_content({"merchant": "Blue Bottle Cafe.", "date": "2026-10-02", "amount": "35.68", "category": "Meals"}) == "old.png"


def test_impossible_date_and_unreadable_file_do_not_stop_the_inbox(tmp_path, monkeypatch) -> None:
    for n in "abc":
        (tmp_path / f"{n}.png").write_bytes(n.encode())
    eng = FakeEngine({"a.png": receipt(date="Date: 2026-02-31"), "b.png": receipt()})  # c.png: the engine raises KeyError
    monkeypatch.setattr(inbox, "submit", lambda *a, **k: {"state": "COMPLETED", "id": "t"})
    res = {r["source"]: r for r in run_once(tmp_path, Ledger(tmp_path / ".l.json"), "http://x", eng)}
    assert res["a.png"]["result"] == "NEEDS_REVIEW" and "impossible" in res["a.png"]["reasons"][0]
    assert res["b.png"]["result"] == "SUBMITTED" and res["c.png"]["result"] == "NEEDS_REVIEW"


def test_csv_is_validated_and_nothing_is_silently_lost(tmp_path, monkeypatch) -> None:
    rows = ["merchant,date,amount,category", "Staples,2026-05-01,$12.50,", "Staples,2026-05-01,12.50,", "Cafe,2026-05-01,abc,",
            "Cafe,03/04/2026,5.00,", "Cafe,2026-05-01,5.00,Snacks"]
    (tmp_path / "r.csv").write_text("﻿" + "\n".join(rows) + "\n", encoding="utf-8")  # BOM, like Excel writes
    (tmp_path / "photo.heic").write_bytes(b"x")
    sent: list[dict] = []
    monkeypatch.setattr(inbox, "submit", lambda api, i, **k: sent.append(i) or {"state": "COMPLETED", "id": "t"})
    res = run_once(tmp_path, Ledger(tmp_path / ".l.json"), "http://x", None)
    out = {r["source"]: r["result"] for r in res}
    assert out["r.csv:row2"] == "SUBMITTED" and sent[0]["amount"] == "12.50"  # BOM header and "$12.50" both handled
    assert out["r.csv:row3"] == "NEEDS_REVIEW"  # same content again: parked as a possible duplicate, not dropped
    assert all(out[f"r.csv:row{n}"] == "NEEDS_REVIEW" for n in (4, 5, 6)) and out["photo.heic"] == "NEEDS_REVIEW" and len(sent) == 1


def test_moss_is_not_asked_about_handled_or_rule_known_inputs(tmp_path, monkeypatch) -> None:
    (tmp_path / "r.csv").write_text("merchant,date,amount\nStaples,2026-05-01,9.00\nZyx Unknown Place,2026-05-02,9.00\n", encoding="utf-8")
    asked: list[str] = []

    def cat(m: str, i: str) -> str:
        asked.append(m)
        return "Meals"
    monkeypatch.setattr(inbox, "submit", lambda *a, **k: {"state": "COMPLETED", "id": "t"})
    led = Ledger(tmp_path / ".l.json")
    run_once(tmp_path, led, "http://x", None, categorizer=cat)
    run_once(tmp_path, led, "http://x", None, categorizer=cat)
    assert asked == ["Zyx Unknown Place"] and {r.get("category_source") for r in led.data.values()} == {"rule", "moss"}


def test_sync_categorizer_survives_many_calls_and_logs_failures(caplog) -> None:
    import json as _json

    from apppilot.documents.categorize_llm import sync_categorizer

    class Prov:
        def __init__(self) -> None:
            self.client = None  # a loop-bound resource, like httpx.AsyncClient

        async def complete(self, system, text, json_schema=None):
            loop = asyncio.get_running_loop()
            self.client = self.client or loop
            if self.client is not loop:
                raise RuntimeError("Event loop is closed")
            if "boom" in text:
                raise ValueError("provider down")
            return type("R", (), {"text": _json.dumps({"category": "Meals"})})()
    f = sync_categorizer(Prov())
    assert [f("A", "") for _ in range(5)] == ["Meals"] * 5
    assert f("boom", "") is None and "keeping the rule-based category" in caplog.text


def test_csv_rows_and_missing_values(tmp_path, monkeypatch) -> None:
    (tmp_path / "rows.csv").write_text("merchant,date,amount,category\nStaples,2026-05-01,12.50,\nCity Parking,2026-05-02,,Travel\n", encoding="utf-8")
    sent: list[dict] = []
    monkeypatch.setattr(inbox, "submit", lambda api, i, **k: sent.append(i) or {"state": "COMPLETED", "id": "t"})
    res = run_once(tmp_path, Ledger(tmp_path / ".l.json"), "http://x", None)
    assert [r["result"] for r in res] == ["SUBMITTED", "NEEDS_REVIEW"] and sent[0]["category"] == "Supplies"


def test_dry_run_submits_nothing(tmp_path, monkeypatch) -> None:
    (tmp_path / "a.png").write_bytes(b"A")
    monkeypatch.setattr(inbox, "submit", lambda *a, **k: pytest.fail("dry run must not submit"))
    res = run_once(tmp_path, Ledger(tmp_path / ".l.json"), "http://x", FakeEngine({"a.png": receipt()}), dry_run=True)
    assert res[0]["result"] == "WOULD_SUBMIT"


def test_expense_form_rejects_invalid_input_server_side(srv) -> None:  # noqa: F811
    base, c = srv
    url = f"{base}/demo/expenses/submit"
    ok = {"merchant": "Cafe", "date": "2026-10-02", "amount": "5.00", "category": "Meals"}
    for bad in ({"date": "2026-02-31"}, {"amount": "-1"}, {"amount": "nan"}, {"category": "Yachts"}, {"merchant": " "}):
        assert httpx.post(url, data={**ok, **bad}, follow_redirects=False).status_code == 422
    assert httpx.post(url, data=ok, follow_redirects=False).status_code == 303


def test_expense_form_journey_teach_once_then_submit(srv) -> None:  # noqa: F811
    base, c = srv
    b = c.post("/demo/bootstrap-expenses", timeout=300)
    assert b.status_code == 201, b.text
    body = b.json()
    assert body["validation"]["passed"] and body["activated"], body["validation"]  # covers number/date inputs (recorder role fix)
    httpx.post(f"{base}/demo/__reset")
    task = inbox.submit(f"{base}", {"merchant": "Office Depot", "date": "2026-07-15", "amount": "64.59", "category": "Supplies"})
    assert task["state"] == "COMPLETED", task
    claims = httpx.get(f"{base}/demo/expenses/__oracle/claims").json()
    assert [(x["merchant"], x["date"], x["amount"], x["category"]) for x in claims] == [("Office Depot", "2026-07-15", 64.59, "Supplies")]
