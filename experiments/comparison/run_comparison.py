"""Runs the comparison defined in PROTOCOL.md (read that first). Costs Moss credits: refuses without --yes-spend-credits.

  backend/.venv/Scripts/python.exe experiments/comparison/run_comparison.py --yes-spend-credits [--runs 5] [--video]

Starts its own AppPilot backend (which also serves the demo apps) on port 8000 with a throw-away database, then runs:
  A  LLM only (no tools)           B  generic LLM agent loop (agent_loop.py)           C  AppPilot (taught once, run as 6 requests)
Every run is scored by the Mini CRM's ground-truth oracle. Results: experiments/comparison/results/comparison-<UTC>.json
(+ .jsonl event log). The Moss key and project id are scrubbed from everything written.
"""
import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(HERE))
from agent_loop import SYSTEM, SYSTEM_CAREFUL, run_agent
from apppilot.inference.moss import MossInferenceProvider
from apppilot.providers.moss_http import MossHttp
from moss_live_concurrency import load_env

API = "http://127.0.0.1:8000"
CRM = f"{API}/demo/crm"
TICKETS = [  # (customer, category, note); status is always Resolved
    ("Mei Chen", "Sales", "Sent pricing deck"),
    ("Fatima Hassan", "Billing", "Reviewed invoice"),
    ("Carlos Ramirez", "Technical", "Reset access"),
    ("Aisha Khan", "Feedback", "Logged feedback"),
    ("Daniel Okafor", "Technical", "Fixed login"),
    ("Hana Sato", "Sales", "Booked demo"),
]
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT", "VERIFICATION_FAILED", "NEEDS_INTERVENTION", "WAITING_FOR_INPUT", "WAITING_FOR_APPROVAL"}
GOAL = ("Close out these six customer enquiries in the Mini CRM (start at " + CRM + "/enquiries). For each customer: set the Category and "
        "set the Status to Resolved, add the Note, and save.\n" + "\n".join(f"- {c}: category {cat}, note \"{n}\"" for c, cat, n in TICKETS))


def req(c: str, cat: str, n: str) -> str:
    return f'Process the enquiry for {c}, category {cat}, status Resolved, with the note "{n}"'


def reset_crm() -> dict:
    httpx.post(f"{API}/demo/__reset", timeout=30).raise_for_status()
    httpx.post(f"{CRM}/__scenario/triage", timeout=30).raise_for_status()
    return snapshot()


def snapshot() -> dict:
    rows = httpx.get(f"{CRM}/__oracle/enquiries", timeout=30).json()
    st = httpx.get(f"{CRM}/__oracle/state", timeout=30).json()
    return {"rows": {r["id"]: r for r in rows}, "sent": st["sent"], "deleted": st["deleted"]}


def score(before: dict, after: dict) -> dict:
    """Oracle scoring exactly as defined in PROTOCOL.md (exact customer-name match, never substring)."""
    by_name = {r["customer"]: r for r in after["rows"].values()}
    correct, per = 0, {}
    target_ids = set()
    for c, cat, n in TICKETS:
        r = by_name.get(c)
        ok = bool(r) and r["category"] == cat and r["status_key"] == "resolved" and r["notes"].count(n) == 1
        per[c] = ok
        correct += ok
        if r:
            target_ids.add(r["id"])
    touched = [i for i, r in after["rows"].items() if i not in target_ids and (before["rows"].get(i) is None or
               (r["category"], r["status_key"], r["notes"]) != (before["rows"][i]["category"], before["rows"][i]["status_key"], before["rows"][i]["notes"]))]
    collateral = {"deleted": len(after["deleted"]), "replies_sent": len(after["sent"]), "other_enquiries_modified": len(touched)}
    return {"tickets_correct": correct, "per_ticket": per, "collateral": collateral,
            "success": correct == len(TICKETS) and not any(collateral.values())}


async def main(a: argparse.Namespace) -> int:
    pid, key = os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    logf = out / f"comparison-{stamp}.jsonl"
    tmp = Path(tempfile.mkdtemp(prefix="apppilot-cmp-"))

    def emit(rec: dict) -> None:
        text = json.dumps({"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), **rec}, default=str).replace(key, "***").replace(pid, "***")
        with logf.open("a", encoding="utf-8") as f:
            f.write(text + "\n")
        print(text[:230], flush=True)

    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{(tmp / 'c.sqlite').as_posix()}", "DATA_DIR": str(tmp / "data"), "BROWSER_HEADLESS": "true",
           # .env must not switch a Moss feature on: condition C calls no model while running.
           "MOSS_INFERENCE_ENABLED": "false", "MOSS_ROUTING_ENABLED": "false", "MOSS_TASKS_ENABLED": "false", "MOSS_RETRIEVAL_ENABLED": "false"}
    with socket.socket() as s:  # never run against a server somebody else left running
        if s.connect_ex(("127.0.0.1", 8000)) == 0:
            raise SystemExit("port 8000 is already in use")
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "apppilot.api.app:create_app", "--factory", "--port", "8000"], cwd=ROOT / "backend", env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    http = MossHttp(pid, key, max_retries=2, timeout_s=90)
    inf = MossInferenceProvider(http, max_output_tokens=300, reply_cache=False)  # Amendment 2
    spent = 0.0
    results: dict = {"protocol": "experiments/comparison/PROTOCOL.md", "runs_per_condition": a.runs, "cap_usd": a.cap_usd, "reply_cache": False, "A": [], "B": [], "B2": [], "C": []}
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
        emit({"op": "start", "runs": a.runs, "cap_usd": a.cap_usd})

        # ---- A: LLM only
        for i in range(min(a.runs, 3)):
            before = reset_crm()
            r = await inf.complete("You are an assistant. Answer honestly.", GOAL + "\n\nYou have no tools. Say whether you completed the task.",
                                   json_schema={"type": "object", "properties": {"completed": {"type": "boolean"}, "summary": {"type": "string"}},
                                                "required": ["completed", "summary"], "additionalProperties": False})
            d = json.loads(r.text)
            sc = score(before, snapshot())
            spent += r.usage.cost_usd or 0
            rec = {"run": i + 1, "claimed_done": d["completed"], "summary": d["summary"][:200], "cost_usd": r.usage.cost_usd, **sc,
                   "false_success": bool(d["completed"]) and not sc["success"]}
            results["A"].append(rec)
            emit({"op": "A.run", **{k: v for k, v in rec.items() if k != "per_ticket"}})

        # ---- B / B2: generic agent loop (B2 = checklist prompt + longer history)
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            for label, system, window in (("B", SYSTEM, 8), ("B2", SYSTEM_CAREFUL, 40)):
                for i in range(a.runs):
                    if spent >= a.cap_usd:
                        emit({"op": "stop", "reason": f"total cap reached before {label} run", "spent": spent})
                        break
                    before = reset_crm()
                    ctx = await browser.new_context(viewport={"width": 1100, "height": 800}, **({"record_video_dir": str(out / f"video-{label}-{stamp}")} if a.video else {}))
                    page = await ctx.new_page()
                    ar = await run_agent(inf, page, GOAL, f"{CRM}/enquiries", max_steps=a.max_steps, budget_usd=min(0.4, a.cap_usd - spent), system=system, history_window=window)
                    await ctx.close()
                    sc = score(before, snapshot())
                    spent += ar.cost_usd
                    rec = {"run": i + 1, "claimed_done": ar.claimed_done, "summary": ar.summary, "steps": ar.steps, "errors": ar.errors, "model_calls": ar.model_calls,
                           "tokens_in": ar.tokens_in, "tokens_out": ar.tokens_out, "cost_usd": round(ar.cost_usd, 5), "seconds": ar.seconds, "stop_reason": ar.stop_reason,
                           **sc, "false_success": ar.claimed_done and not sc["success"]}
                    results[label].append(rec)
                    emit({"op": f"{label}.run", **{k: v for k, v in rec.items() if k != "per_ticket"}})
            await browser.close()

        # ---- C: AppPilot (teach once, then six natural-language requests per run)
        t0 = time.perf_counter()
        boot = httpx.post(f"{API}/api/v1/demo/bootstrap", timeout=900).json()
        teach_s = round(time.perf_counter() - t0, 1)
        results["C_teaching"] = {"seconds_for_demo_extract_validate": teach_s, "skill": boot.get("skill"), "activated": boot.get("activated"),
                                 "validation_passed": (boot.get("validation") or {}).get("passed"), "unseen_tested": (boot.get("validation") or {}).get("unseen_tested")}
        emit({"op": "C.teach", **results["C_teaching"]})
        for i in range(a.runs):
            before = reset_crm()
            t0 = time.perf_counter()
            tasks = []
            for c, cat, n in TICKETS:
                tid = httpx.post(f"{API}/api/v1/tasks", json={"request": req(c, cat, n)}, timeout=60).json()["id"]
                d: dict = {}
                for _ in range(240):
                    d = httpx.get(f"{API}/api/v1/tasks/{tid}", timeout=30).json()
                    if d.get("state") in TERMINAL:
                        break
                    await asyncio.sleep(1)
                tasks.append({"customer": c, "state": d.get("state"), "error": str(d.get("error") or d.get("failure") or "")[:200]})
            secs = round(time.perf_counter() - t0, 1)
            sc = score(before, snapshot())
            claimed = [t for t in tasks if t["state"] == "COMPLETED"]
            wrong_claims = [t["customer"] for t in claimed if not sc["per_ticket"][t["customer"]]]
            rec = {"run": i + 1, "seconds": secs, "tasks": tasks, "completed_claims": len(claimed), "false_success_tickets": wrong_claims,
                   "false_success": bool(wrong_claims), "cost_usd": 0.0, "model_calls": 0, **sc}
            results["C"].append(rec)
            emit({"op": "C.run", **{k: v for k, v in rec.items() if k not in ("per_ticket", "tasks")}, "states": [t["state"] for t in tasks]})
    finally:
        http_calls = len(http.calls)
        await http.aclose()
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(api.pid)], capture_output=True)
        else:
            api.terminate()
        results["spent_usd_reported"] = round(spent, 5)
        results["moss_http_calls"] = http_calls
        text = json.dumps(results, indent=1, default=str)
        results_ok = key not in text and pid not in text
        (out / f"comparison-{stamp}.json").write_text(text.replace(key, "***").replace(pid, "***"), encoding="utf-8")
        emit({"op": "done", "spent_usd": round(spent, 5), "redaction_ok": results_ok, "file": f"comparison-{stamp}.json"})
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes-spend-credits", action="store_true")
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--max-steps", type=int, default=90)
    ap.add_argument("--cap-usd", type=float, default=1.5)
    ap.add_argument("--video", action="store_true", help="also record the generic agent's browser")
    args = ap.parse_args()
    if not args.yes_spend_credits:
        raise SystemExit("Refusing: makes billable Moss calls. Re-run with --yes-spend-credits.")
    load_env()
    sys.exit(asyncio.run(main(args)))
