"""End-to-end evaluation of the receipt -> expense-form pipeline. No model, no credits (OCR is local).

For each receipt set it: resets the form, runs the inbox (OCR -> parse -> AppPilot skill -> independent verification), reruns it
(must submit nothing), adds a re-photographed duplicate (must be parked), and compares the form's ORACLE (what it really recorded)
with the known truth. Sets: `dev` (the 12 receipts the parser was tuned on) and `heldout` (24 new receipts, different seed).
Run: cd backend && uv run --extra ocr python ../experiments/documents/pipeline_eval.py  -> experiments/documents/results/pipeline_eval.json
"""
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(HERE))
from apppilot.documents.inbox import Ledger, run_once
from apppilot.documents.ocr import RapidOcrEngine
from make_receipts import make

API = "http://127.0.0.1:8000"


def norm(s: str) -> str:
    return s.replace(" ", "").lower()


def evaluate(name: str, folder: Path, truth: list[dict], engine: RapidOcrEngine) -> dict:
    httpx.post(f"{API}/demo/__reset", timeout=30).raise_for_status()
    ledger = Ledger(folder / ".ledger.json")
    t0 = time.perf_counter()
    first = run_once(folder, ledger, API, engine)
    secs = round(time.perf_counter() - t0, 1)
    claims = httpx.get(f"{API}/demo/expenses/__oracle/claims", timeout=30).json()
    run_once(folder, ledger, API, engine)
    after_second = httpx.get(f"{API}/demo/expenses/__oracle/claims", timeout=30).json()
    # a re-photographed copy of receipt 1: different bytes, same content
    src = folder / truth[0]["file"]
    im = Image.open(src).convert("RGB")
    im.putpixel((0, 0), (1, 2, 3))
    im.save(folder / "receipt-01-rephotographed.png")
    third = run_once(folder, ledger, API, engine)
    after_third = httpx.get(f"{API}/demo/expenses/__oracle/claims", timeout=30).json()

    by_truth = {(norm(t["merchant"]), t["date"], round(t["total"], 2), t["category"]) for t in truth if not t["expected_review"]}
    got = [(norm(c["merchant"]), c["date"], round(c["amount"], 2), c["category"]) for c in claims]
    correct = sum(g in by_truth for g in got)
    exp_review = [t["file"] for t in truth if t["expected_review"]]
    reviewed = [r["source"] for r in first if r["result"] == "NEEDS_REVIEW"]
    return {
        "set": name, "receipts": len(truth), "seconds_first_pass": secs,
        "submitted": len(claims), "submitted_correct": correct, "submitted_wrong": len(claims) - correct,
        "parked_for_review": len(reviewed), "review_expected": len(exp_review),
        "expected_review_parked": sum(f in reviewed for f in exp_review),
        "unexpected_review": [r for r in first if r["result"] == "NEEDS_REVIEW" and r["source"] not in exp_review],
        "failed_runs": [r for r in first if r["result"] == "UNCERTAIN"],
        "second_pass_new_submissions": len(after_second) - len(claims),
        "rephotographed_duplicate_parked": any(r["source"] == "receipt-01-rephotographed.png" and r["result"] == "NEEDS_REVIEW" for r in third) and len(after_third) == len(after_second),
        "wrong_details": [{"got": g} for g in got if g not in by_truth],
    }


def require_free_port(port: int) -> None:
    """Never evaluate against a server somebody else left running."""
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"port {port} is already in use")


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="apppilot-docs-"))
    env = {**__import__("os").environ, "DATABASE_URL": f"sqlite+aiosqlite:///{(tmp / 'd.sqlite').as_posix()}", "DATA_DIR": str(tmp / "data"), "BROWSER_HEADLESS": "true",
           # Blank credentials and flags (these win over .env): this evaluation must never spend credits.
           "MOSS_PROJECT_ID": "", "MOSS_PROJECT_KEY": "", "MOSS_INFERENCE_ENABLED": "false", "MOSS_ROUTING_ENABLED": "false",
           "MOSS_TASKS_ENABLED": "false", "MOSS_RETRIEVAL_ENABLED": "false"}
    require_free_port(8000)
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "apppilot.api.app:create_app", "--factory", "--port", "8000"], cwd=ROOT / "backend", env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(120):
            try:
                if httpx.get(f"{API}/health").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        else:
            raise SystemExit("backend did not start")
        t0 = time.perf_counter()
        boot = httpx.post(f"{API}/api/v1/demo/bootstrap-expenses", timeout=600).json()
        teach = {"seconds": round(time.perf_counter() - t0, 1), "activated": boot.get("activated"), "unseen_tested": (boot.get("validation") or {}).get("unseen_tested")}
        engine = RapidOcrEngine()
        results = []
        dev = tmp / "dev"
        shutil.copytree(HERE / "receipts", dev)
        (dev / "truth.json").unlink()
        results.append(evaluate("dev (12, parser tuned on these)", dev, json.loads((HERE / "receipts/truth.json").read_text(encoding="utf-8")), engine))
        held = tmp / "heldout"
        truth = make(24, seed=99, out=held)
        (held / "truth.json").unlink()
        results.append(evaluate("heldout (24, new seed)", held, truth, engine))
        out = {"teach": teach, "engine": engine.name, "sets": results}
        (HERE / "results").mkdir(exist_ok=True)
        (HERE / "results/pipeline_eval.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
        print(json.dumps(out, indent=1))
    finally:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(api.pid)], capture_output=True)
        else:
            api.terminate()


if __name__ == "__main__":
    main()
