"""Live check that AppPilot's own Moss client recovers from real 429s (retry honours Retry-After). Costs credits (about 30 tiny calls).
Run with the venv python:  backend/.venv/Scripts/python.exe scripts/moss_live_retry_check.py --yes-spend-credits
Writes experiments/moss/logs/retry-<utc>.jsonl (statuses/request ids only; key and project id scrubbed)."""
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
from apppilot.inference.moss import MossInferenceProvider
from apppilot.providers.moss_http import MossHttp
from moss_live_concurrency import load_env

N = 30


async def main() -> int:
    pid, key = os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
    http = MossHttp(pid, key, base_url="https://inference.moss.dev/v1", max_retries=3)
    prov = MossInferenceProvider(http, max_output_tokens=16)
    out = {"ok": 0, "failed": 0}

    async def one() -> None:
        try:
            await prov.complete("Reply briefly.", "hi")
            out["ok"] += 1
        except Exception as e:  # noqa: BLE001
            out["failed"] += 1
            out.setdefault("errors", []).append(str(e)[:160])

    t = datetime.now(UTC)
    await asyncio.gather(*(one() for _ in range(N)))
    statuses: dict[str, int] = {}
    for c in http.calls:
        statuses[str(c["status"])] = statuses.get(str(c["status"]), 0) + 1
    rec = {"ts": t.isoformat(timespec="milliseconds"), "op": "retry_check", "parallel": N, "max_retries": 3, **out, "http_status_counts": statuses,
           "calls": list(http.calls)}
    text = json.dumps(rec, default=str).replace(key, "***").replace(pid, "***")
    log = ROOT / "experiments" / "moss" / "logs" / f"retry-{t.strftime('%Y%m%dT%H%M%SZ')}.jsonl"
    log.write_text(text + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in rec.items() if k != "calls"}), "| key in log:", key in text)
    await http.aclose()
    return 0 if out["failed"] == 0 else 1


if __name__ == "__main__":
    if "--yes-spend-credits" not in sys.argv:
        raise SystemExit("Refusing: makes billable calls. Re-run with --yes-spend-credits.")
    load_env()
    sys.exit(asyncio.run(main()))
