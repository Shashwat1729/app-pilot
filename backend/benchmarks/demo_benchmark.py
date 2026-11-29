"""Measures the real pipeline on the bundled Mini CRM: teach once, then run N unseen requests.

Run:  uv run python -m benchmarks.demo_benchmark [N]
Reports verified-success rate (independent checks AND oracle ground truth) and wall-clock time. No network, no keys.
"""
from __future__ import annotations

import json
import platform
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn

from apppilot.api.app import create_app
from apppilot.core.config import Settings

CUSTOMERS = ["Daniel Okafor", "Mei Chen", "Carlos Ramirez", "Fatima Hassan", "Oliver Bennett", "Aisha Khan", "Noah Larsen"]


def main(n: int) -> None:
    tmp = Path(tempfile.mkdtemp())
    st = Settings(database_url=f"sqlite+aiosqlite:///{(tmp / 'b.sqlite').as_posix()}", data_dir=tmp / "data", app_env="test",
                  public_base_url="http://127.0.0.1:8765", browser_headless=True, rate_limit_per_minute=1000, _env_file=None)
    server = uvicorn.Server(uvicorn.Config(create_app(st), host="127.0.0.1", port=8765, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    c = httpx.Client(base_url="http://127.0.0.1:8765/api/v1", timeout=300)
    t0 = time.time()
    boot = c.post("/demo/bootstrap").json()
    teach_s = time.time() - t0
    rows = []
    for i in range(n):
        who = CUSTOMERS[i % len(CUSTOMERS)]
        want = {"category": ["Billing", "Technical", "Sales"][i % 3], "status": ["Resolved", "In progress"][i % 2], "note": f"benchmark run {i}"}
        tid = c.post("/tasks", json={"request": f'Process the enquiry for {who}, category {want["category"]}, status {want["status"]}, with the note "{want["note"]}"'}).json()["id"]
        while (t := c.get(f"/tasks/{tid}").json())["state"] not in {"COMPLETED", "FAILED", "VERIFICATION_FAILED", "TIMED_OUT", "NEEDS_INTERVENTION"}:
            time.sleep(0.3)
        truth = httpx.get("http://127.0.0.1:8765/demo/crm/__oracle/enquiries", params={"customer": who}).json()[0]
        oracle_ok = (truth["category"], truth["status"], truth["notes"][-1:]) == (want["category"], want["status"], [want["note"]])
        rows.append((t["state"], bool(t["report"].get("verified")), oracle_ok, t["report"].get("duration_ms") or 0))
    ok = sum(1 for s, v, o, _ in rows if s == "COMPLETED" and v and o)
    d = [r[3] for r in rows]
    print(f"teach+validate+activate: {teach_s:.1f}s (validation passed: {boot['validation']['passed']})")
    print(f"false successes (verified but oracle disagrees): {sum(1 for s_, v, o, _ in rows if v and not o)}")
    print(f"runs: {n}  verified-and-oracle-correct: {ok}/{n}  mean run: {statistics.mean(d):.0f} ms  median: {statistics.median(d):.0f} ms  max: {max(d)} ms")
    out = Path(__file__).resolve().parents[2] / "docs" / "benchmarks" / "results"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out / f"demo-crm-{stamp}.json").write_text(json.dumps({
        "benchmark": "demo-crm-reuse", "n": n, "date": stamp, "platform": platform.platform(), "python": platform.python_version(),
        "condition": "learned skill reused on unseen inputs (no failure memory, no adaptation); from-scratch/LLM conditions not run (need a model provider)",
        "teach_seconds": round(teach_s, 2), "validation_passed": boot["validation"]["passed"],
        "verified_and_oracle_correct": ok, "false_success": sum(1 for s_, v, o, _ in rows if v and not o),
        "durations_ms": d, "rows": [{"state": a, "verified": b, "oracle_ok": c_, "duration_ms": e} for a, b, c_, e in rows]}, indent=2), encoding="utf-8")
    server.should_exit = True


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
