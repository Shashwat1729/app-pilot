"""One capped live probe: does Moss Inference (/v1/responses) accept an image? Costs credits (a few cents at most); refuses without --yes-spend-credits.
Tries the OpenAI-Responses-shaped `input_image` content part. Records status, request id and the (truncated) reply or error body. Log: experiments/moss/logs/vision-<UTC>.jsonl
Run: backend/.venv/Scripts/python.exe scripts/moss_live_vision_probe.py --yes-spend-credits"""
import base64
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from moss_live_concurrency import load_env

if "--yes-spend-credits" not in sys.argv:
    raise SystemExit("Refusing: makes a billable Moss call. Re-run with --yes-spend-credits.")
load_env()
pid, key = os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
img = base64.b64encode((ROOT / "experiments/documents/receipts/receipt-01.png").read_bytes()).decode()
log = ROOT / "experiments/moss/logs" / f"vision-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.jsonl"
body = {"model": "moss/fastlane-1", "max_output_tokens": 120, "input": [{"role": "user", "content": [
    {"type": "input_text", "text": "Read this receipt. Reply with merchant, date and total only."},
    {"type": "input_image", "image_url": f"data:image/png;base64,{img}"}]}]}
t = time.perf_counter()
r = httpx.post("https://inference.moss.dev/v1/responses", json=body, headers={"Authorization": f"Bearer {pid}:{key}"}, timeout=90)
rec = {"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), "op": "vision.input_image", "status": r.status_code, "ms": round((time.perf_counter() - t) * 1000),
       "request_id": r.headers.get("x-moss-request-id"), "image_bytes": len(img) * 3 // 4, "body": r.text[:900]}
text = json.dumps(rec).replace(key, "***").replace(pid, "***")
log.write_text(text + "\n", encoding="utf-8")
print(text[:1300])
