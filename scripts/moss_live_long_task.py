"""Two live Moss Tasks runs with hard caps. Costs credits (about $0.05 to $0.15 reported): refuses without --yes-spend-credits.

A) a multi-page goal run to completion with a status timeline (polled every 3 s);  B) a task cancelled while it is still running.
Each task carries a 90 s / --max-task-usd limit; the finally block cancels anything still alive. Key and project id are scrubbed.
Run with the venv python:  backend/.venv/Scripts/python.exe scripts/moss_live_long_task.py --yes-spend-credits
Log: experiments/moss/logs/long-task-<UTC>.jsonl"""
import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
from apppilot.execution.interfaces import TaskRequest
from apppilot.providers.moss_http import MossHttp
from apppilot.providers.moss_tasks import MossTasksProvider
from moss_live_concurrency import load_env

GOAL_A = ("Open the page, follow the 'More information' link, and report the main heading of the page you land on and the first sentence "
          "of its first paragraph. Do nothing else.")
GOAL_B = "Open the page, then follow the 'More information' link, then read both pages carefully and summarise each in two sentences."


async def main(a: argparse.Namespace) -> int:
    pid, key = os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
    log = ROOT / "experiments" / "moss" / "logs" / f"long-task-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.jsonl"

    def emit(rec: dict) -> None:
        text = json.dumps({"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), **rec}, default=str).replace(key, "***").replace(pid, "***")
        with log.open("a", encoding="utf-8") as f:
            f.write(text + "\n")
        print(text[:260])

    http = MossHttp(pid, key, max_retries=0, timeout_s=90)
    tasks = MossTasksProvider(http, max_cost_usd=a.max_task_usd, poll_s=3)
    live: set[str] = set()
    spent = 0.0
    try:
        for label, goal in (("A_complete", GOAL_A), ("B_cancel_midrun", GOAL_B)):
            req = TaskRequest(kind="goal", goal=goal, base_url="https://example.com", timeout_s=90, idempotency_key=f"apppilot-{label}-{uuid.uuid4()}")
            t = await tasks.create_task(req)
            live.add(t.id)
            emit({"op": "created", "label": label, "task_id": t.id, "status": t.status.value})
            t0, last = time.perf_counter(), None
            while True:
                cur = await tasks.get_task(t.id)
                if cur.status.value != last:
                    last = cur.status.value
                    emit({"op": "status", "label": label, "status": last, "elapsed_s": round(time.perf_counter() - t0, 1)})
                if label == "B_cancel_midrun" and time.perf_counter() - t0 > 6 and last not in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                    c = await tasks.cancel_task(t.id)
                    emit({"op": "cancel_midrun", "result_status": c.status.value, "elapsed_s": round(time.perf_counter() - t0, 1)})
                    await asyncio.sleep(4)
                    cur = await tasks.get_task(t.id)
                    break
                if last in {"SUCCEEDED", "FAILED", "CANCELLED"} or time.perf_counter() - t0 > 120:
                    break
                await asyncio.sleep(3)
            live.discard(t.id) if cur.status.value in {"SUCCEEDED", "FAILED", "CANCELLED"} else None
            cost = cur.cost.model_dump() if cur.cost else None
            spent += (cur.cost.amount or 0) if cur.cost else 0
            emit({"op": "result", "label": label, "status": cur.status.value, "outputs": str(cur.outputs)[:1500], "cost": cost, "error": cur.error,
                  "elapsed_s": round(time.perf_counter() - t0, 1)})
            if spent >= a.budget_usd:
                emit({"op": "stop", "reason": "budget reached"})
                break
    finally:
        for tid in live:
            try:
                await tasks.cancel_task(tid)
                emit({"op": "cancel_on_exit", "task_id": tid})
            except Exception as e:  # noqa: BLE001
                emit({"op": "cancel_on_exit_failed", "task_id": tid, "error": type(e).__name__})
        emit({"op": "summary", "reported_spend_usd": round(spent, 6), "http_calls": len(http.calls), "statuses": sorted({c["status"] for c in http.calls})})
        await http.aclose()
        text = log.read_text(encoding="utf-8")
        emit({"op": "redaction_check", "contains_key": key in text, "contains_project_id": pid in text})
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes-spend-credits", action="store_true")
    ap.add_argument("--max-task-usd", type=float, default=0.2)
    ap.add_argument("--budget-usd", type=float, default=0.3)
    args = ap.parse_args()
    if not args.yes_spend_credits:
        raise SystemExit("Refusing: makes billable Tasks calls. Re-run with --yes-spend-credits.")
    load_env()
    log_dir = ROOT / "experiments" / "moss" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    sys.exit(asyncio.run(main(args)))
