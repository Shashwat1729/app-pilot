"""The index arm of PROTOCOL.md: one Moss retrieval document per skill, queried with each request. COSTS CREDITS (small).

Needs the Moss SDK's native library, which did not load on the Windows test machine; run under Linux from the repo root:
  uv run --no-project --with moss --with pydantic python experiments/routing/run_index.py --yes-spend-credits
Creates the index `apppilot-skills` if it does not exist (the Developer plan allows 3 indexes). --delete removes it afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts"), str(HERE)]

from dataset import REQUESTS, SKILLS  # noqa: E402
from moss_live_check import load_env  # noqa: E402

from apppilot.skills.matching import skill_document  # noqa: E402

INDEX = "apppilot-skills"
MODEL = "moss-minilm"


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pos = [r for r in rows if r["expected"]]
    neg = [r for r in rows if not r["expected"]]
    top1 = sum(1 for r in pos if r["hits"] and r["hits"][0][0] == r["expected"])
    top3 = sum(1 for r in pos if r["expected"] in [h[0] for h in r["hits"][:3]])
    best = (-1, 0.0, 0, 0)
    for cut in sorted({h[1] for r in rows for h in r["hits"][:1]} | {0.0}):  # accept the first hit only if its score reaches `cut`
        right = sum(1 for r in pos if r["hits"] and r["hits"][0][1] >= cut and r["hits"][0][0] == r["expected"])
        false_accepts = sum(1 for r in neg if r["hits"] and r["hits"][0][1] >= cut)
        total = right + len(neg) - false_accepts
        if total > best[0]:
            best = (total, cut, right, false_accepts)
    lat = sorted(r["latency_ms"] for r in rows)
    return {"top1": f"{top1}/{len(pos)}", "top3": f"{top3}/{len(pos)}", "false_accepts_without_threshold": f"{sum(1 for r in neg if r['hits'])}/{len(neg)}",
            "best_threshold_fitted_on_this_set": {"score": round(best[1], 4), "right_skill": f"{best[2]}/{len(pos)}", "false_accepts": f"{best[3]}/{len(neg)}"},
            "query_latency_p50_ms": round(statistics.median(lat), 2), "query_latency_p90_ms": round(lat[int(0.9 * (len(lat) - 1))], 2)}


async def main(a: argparse.Namespace) -> int:
    if not a.yes_spend_credits:
        raise SystemExit("this costs credits: add --yes-spend-credits (nothing was sent)")
    load_env()
    pid, key = os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
    from moss import DocumentInfo, MossClient, QueryOptions

    log = HERE / "logs" / f"index-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.jsonl"

    def emit(rec: dict[str, Any]) -> None:
        text = json.dumps(rec, default=str).replace(key, "***").replace(pid, "***")
        with log.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")

    emit({"type": "header", "dataset_sha256": hashlib.sha256((HERE / "dataset.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest(), "index": INDEX, "model": MODEL})
    client = MossClient(pid, key)
    existing = [i.name for i in await client.list_indexes()]
    if INDEX not in existing:
        docs = [DocumentInfo(id=s.id, text=skill_document(s), metadata={"application": s.applications[0].id}) for s in SKILLS]
        started = time.perf_counter()
        await client.create_index(INDEX, docs, MODEL)
        emit({"type": "created", "docs": len(docs), "seconds": round(time.perf_counter() - started, 1)})
        print(f"created {INDEX} in {time.perf_counter() - started:.1f} s")
    started = time.perf_counter()
    await client.load_index(INDEX)
    emit({"type": "loaded", "seconds": round(time.perf_counter() - started, 2)})
    print(f"loaded in {time.perf_counter() - started:.2f} s")
    for mode, alpha in (("default", None), ("semantic_only", 1.0), ("keyword_only", 0.0)):
        rows = []
        for i, (request, expected, _) in enumerate(REQUESTS):
            opts = QueryOptions(top_k=3) if alpha is None else QueryOptions(top_k=3, alpha=alpha)
            started = time.perf_counter()
            res = await client.query(INDEX, request, opts)
            row = {"type": "query", "mode": mode, "i": i, "request": request, "expected": expected,
                   "latency_ms": round((time.perf_counter() - started) * 1000, 2), "hits": [(d.id, round(float(d.score), 4)) for d in res.docs]}
            rows.append(row)
            emit(row)
        summary = {"type": "summary", "mode": mode, **summarise(rows)}
        emit(summary)
        print(json.dumps(summary))
    if a.delete:
        await client.delete_index(INDEX)
        emit({"type": "deleted"})
    print("log:", log)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--delete", action="store_true")
    ap.add_argument("--yes-spend-credits", action="store_true")
    sys.exit(asyncio.run(main(ap.parse_args())))
