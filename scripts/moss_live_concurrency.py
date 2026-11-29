"""Small, capped concurrency / rate-limit probe for Moss Inference. Costs credits: refuses without --yes-spend-credits.

Fires at most 2 bursts (default 10, then 30 parallel calls) of the cheapest possible request (16 output tokens). Records per-call HTTP status,
latency, request id and rate-limit related headers, so 429 behaviour (if any) is observed rather than assumed. A 5xx cannot be provoked on
demand, so it is only recorded if it happens. Stops after the first burst that produces a 429, or on any 401/402/403.
Worst case about 40 calls, well under one cent. Run:  python scripts/moss_live_concurrency.py --yes-spend-credits   (venv python, not `uv run`)
"""
import argparse
import asyncio
import json
import os
import platform
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
URL = "https://inference.moss.dev/v1/responses"
MODEL = "moss/fastlane-1"
HEADERS_OF_INTEREST = {"x-moss-request-id", "retry-after", "x-should-retry", "content-type"}


def load_env() -> None:
    """Read .env (quotes, `export `, inline comments tolerated). .env wins over stale shell variables."""
    f = ROOT / ".env"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip().removeprefix("export ").strip()
        if "=" not in line or line.startswith("#"):
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if v[:1] in "\"'" and v[-1:] == v[:1] and len(v) >= 2:
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #", 1)[0].strip()
        os.environ[k.strip()] = v


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


async def main(a: argparse.Namespace) -> int:
    pid, key = os.environ.get("MOSS_PROJECT_ID", ""), os.environ.get("MOSS_PROJECT_KEY", "")
    if not pid or not key:
        raise SystemExit("MOSS_PROJECT_ID / MOSS_PROJECT_KEY missing from .env (nothing was sent).")
    print(f"preflight ok: project id {len(pid)} chars, key {len(key)} chars (values never printed)")
    log = ROOT / "experiments" / "moss" / "logs" / f"concurrency-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)

    def emit(rec: dict) -> None:
        text = json.dumps({"ts": now(), **rec}, default=str).replace(key, "***").replace(pid, "***")
        with log.open("a", encoding="utf-8") as f:
            f.write(text + "\n")
        print(text[:300])

    emit({"op": "run.start", "script": "moss_live_concurrency.py", "python": platform.python_version(), "os": platform.system(),
          "httpx": httpx.__version__, "bursts": a.bursts})
    seen: dict[str, int] = {}
    stop = False
    async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Bearer {pid}:{key}"}) as c:
        async def one(burst: int, i: int) -> None:
            t = time.perf_counter()
            try:
                r = await c.post(URL, json={"model": MODEL, "input": "hi", "max_output_tokens": 16})
                keep = {k: v for k, v in r.headers.items() if k.lower() in HEADERS_OF_INTEREST or "ratelimit" in k.lower() or "rate-limit" in k.lower()}
                body = r.text[:200] if r.status_code >= 400 else ""
                emit({"op": "call", "burst": burst, "i": i, "status": r.status_code, "ms": round((time.perf_counter() - t) * 1000), "headers": keep, "body": body})
                seen[str(r.status_code)] = seen.get(str(r.status_code), 0) + 1
            except httpx.HTTPError as e:
                emit({"op": "call", "burst": burst, "i": i, "error": type(e).__name__, "ms": round((time.perf_counter() - t) * 1000)})
                seen["error"] = seen.get("error", 0) + 1

        for n, size in enumerate(a.bursts):
            if stop:
                break
            before = dict(seen)
            emit({"op": "burst.start", "burst": n, "parallel": size})
            t = time.perf_counter()
            await asyncio.gather(*(one(n, i) for i in range(size)))
            delta = {k: v - before.get(k, 0) for k, v in seen.items() if v - before.get(k, 0)}
            emit({"op": "burst.end", "burst": n, "parallel": size, "ms": round((time.perf_counter() - t) * 1000), "status_counts": delta})
            if any(k in delta for k in ("401", "402", "403")):
                emit({"op": "run.abort", "reason": "auth or credit failure; no further calls"})
                stop = True
            elif "429" in delta:
                emit({"op": "run.note", "reason": "429 observed; no larger burst will be sent"})
                stop = True
            await asyncio.sleep(2)
    text = log.read_text(encoding="utf-8")
    emit({"op": "summary", "status_counts_total": seen, "log": log.name})
    emit({"op": "redaction_check", "contains_key": key in text, "contains_project_id": pid in text})
    return 2 if any(k in seen for k in ("401", "402", "403")) else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes-spend-credits", action="store_true", help="required: acknowledges this makes real, billable calls")
    ap.add_argument("--bursts", type=int, nargs="+", default=[10, 30], help="parallel calls per burst (max 2 bursts, each <= 30)")
    args = ap.parse_args()
    if not args.yes_spend_credits:
        raise SystemExit("Refusing to run: this makes live, billable Moss calls. Re-run with --yes-spend-credits.")
    if len(args.bursts) > 2 or any(not 1 <= b <= 30 for b in args.bursts):
        raise SystemExit("At most 2 bursts of 1..30 parallel calls.")
    load_env()
    sys.exit(asyncio.run(main(args)))
