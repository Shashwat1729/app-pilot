"""Recurring receipt inbox: OCR every new receipt photo / CSV row in a folder and enter it in the expense form through AppPilot.

  backend/.venv/Scripts/python.exe scripts/run_inbox.py --folder ~/receipts [--every 300] [--dry-run] [--api http://127.0.0.1:8000]

Needs: a running AppPilot backend, the skill taught once (`POST /api/v1/demo/bootstrap-expenses` for the bundled demo form, or your own
demonstration for a real form), and `uv sync --extra ocr` for photos. The script itself calls no model unless you add --moss-categories --yes-spend-credits;
a backend with a Moss feature switched on (such as MOSS_ROUTING_ENABLED) still calls Moss for the tasks this script submits. Ledger: <folder>/.inbox-ledger.json"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from apppilot.documents.inbox import Ledger, run_once
from apppilot.documents.ocr import OcrUnavailable, RapidOcrEngine

ap = argparse.ArgumentParser()
ap.add_argument("--folder", type=Path, required=True)
ap.add_argument("--api", default="http://127.0.0.1:8000")
ap.add_argument("--every", type=int, default=0, help="repeat every N seconds (0 = run once)")
ap.add_argument("--moss-categories", action="store_true", help="ask Moss Inference for the category of merchants the keyword rules do not know (needs MOSS_PROJECT_ID/KEY; sends only the merchant name)")
ap.add_argument("--yes-spend-credits", action="store_true", help="required with --moss-categories: those calls are billable")
ap.add_argument("--token", default=os.environ.get("APPPILOT_TOKEN", ""), help="API bearer token (AUTH_MODE=token); default: $APPPILOT_TOKEN")
ap.add_argument("--dry-run", action="store_true", help="extract and print, submit nothing")
a = ap.parse_args()
if a.moss_categories and not a.yes_spend_credits:
    ap.error("--moss-categories makes billable Moss calls; add --yes-spend-credits")
try:
    engine = RapidOcrEngine()
except OcrUnavailable as e:
    print("warning:", e, file=sys.stderr)
    engine = None
categorizer = None
costs: list[float | None] = []  # one entry per readable Moss reply; the script runs outside the backend, so these are only printed
if a.moss_categories:
    from apppilot.documents.categorize_llm import sync_categorizer
    from apppilot.inference.moss import MossInferenceProvider
    from apppilot.providers.moss_http import MossHttp
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from moss_live_concurrency import load_env
    load_env()
    categorizer = sync_categorizer(MossInferenceProvider(MossHttp(os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]), max_output_tokens=60), costs)
ledger = Ledger(a.folder / ".inbox-ledger.json")
headers = {"Authorization": f"Bearer {a.token}"} if a.token else None
while True:
    try:
        rep = run_once(a.folder, ledger, a.api, engine, dry_run=a.dry_run, categorizer=categorizer, headers=headers)
        spent = {"moss_calls": len(costs), "moss_estimated_cost_usd": round(sum(c or 0 for c in costs), 8)} if a.moss_categories else {}
        costs.clear()
        print(json.dumps({"processed": rep, **spent}, indent=1))
    except Exception as e:  # noqa: BLE001 - a failed cycle (backend down, folder briefly unavailable) must not kill a long-running inbox
        if not a.every:
            raise
        print(f"cycle failed, will retry in {a.every}s: {type(e).__name__}: {e}", file=sys.stderr)
    if not a.every:
        break
    time.sleep(a.every)
