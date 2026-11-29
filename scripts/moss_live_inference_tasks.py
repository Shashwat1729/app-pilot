"""ONE live Moss Inference + Tasks run, with hard spend guards. Refuses without --yes-spend-credits.

Run last, from backend/:  uv run python ../scripts/moss_live_inference_tasks.py --yes-spend-credits [--with-task]
Every billable call is capped: inference uses max_output_tokens (64 for real calls, 16 for deliberate-break probes) and the
single Tasks run (opt-in, --with-task) carries limits of 60 s / --max-task-usd (must be <= --budget-usd). The run aborts before
any task is created if the first inference call fails with an auth / credit error, and any task it created is cancelled in a
`finally` block. The key and project id are scrubbed from every record before it is written or printed.
It also tries to BREAK the API on purpose (bad key, bad model, unknown field, empty input, oversize body, idempotent replay)
and records what actually comes back (status, request id, headers), so reported facts come from observation.
Log: experiments/moss/logs/inference-tasks-<UTC>.jsonl (one JSON record per line, each with a UTC timestamp).
"""
import argparse
import asyncio
import json
import os
import platform
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
from apppilot.execution.interfaces import TaskRequest
from apppilot.inference.moss import MossInferenceProvider
from apppilot.providers.moss_http import MossApiError, MossHttp
from apppilot.providers.moss_tasks import MossTasksProvider

ROOT = Path(__file__).resolve().parent.parent
MODEL = "moss/fastlane-1"
AUTH_STOP = {401, 402, 403}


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
    log = ROOT / "experiments" / "moss" / "logs" / f"inference-tasks-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    spent = 0.0

    def scrub(text: str) -> str:
        return text.replace(key, "***").replace(pid, "***")

    def emit(rec: dict) -> None:
        text = scrub(json.dumps({"ts": now(), **rec}, default=str))
        with log.open("a", encoding="utf-8") as f:
            f.write(text + "\n")
        print(text[:300])

    emit({"op": "run.start", "script": "moss_live_inference_tasks.py", "python": platform.python_version(), "os": platform.system(),
          "httpx": httpx.__version__, "args": {"with_task": a.with_task, "task_url": a.task_url, "max_task_usd": a.max_task_usd,
                                               "budget_usd": a.budget_usd}})

    def http_meta(since: int) -> dict:
        """Status / request id of the HTTP responses received since `since` (headers only, never bodies)."""
        return {"http": [{k: v for k, v in c.items() if v is not None} for c in list(http.calls)[since:]]}  # the script makes far fewer calls than the deque cap

    async def timed(op: str, coro):
        t = time.perf_counter()
        n = len(http.calls)
        try:
            r = await coro
            emit({"op": op, "ok": True, "ms": round((time.perf_counter() - t) * 1000), **http_meta(n)})
            return r
        except Exception as e:  # noqa: BLE001 - record exactly what broke
            info = e.to_dict() if isinstance(e, MossApiError) else {}
            emit({"op": op, "ok": False, "ms": round((time.perf_counter() - t) * 1000), "error": f"{type(e).__name__}: {e}"[:600], **info, **http_meta(n)})
            return None

    # no retries so each failure is observed once and costs at most one call
    http = MossHttp(pid, key, max_retries=0, timeout_s=90)
    inf = MossInferenceProvider(http, max_output_tokens=64)
    task_id: str | None = None
    cancelled = False
    tasks = MossTasksProvider(http, max_cost_usd=a.max_task_usd, poll_s=3)
    rc = 0
    try:
        r = await timed("inference.text", inf.complete("Answer in one short sentence.", "What is a web browser?"))
        if not r:
            last = list(http.calls)[-1]["status"] if http.calls else None
            if last in AUTH_STOP:  # bad key / no credits: nothing else can work, so stop spending
                emit({"op": "run.abort", "reason": f"auth or credit failure (HTTP {last}); no further billable calls were made"})
                return 2
            emit({"op": "run.note", "reason": f"first inference call failed (HTTP {last}); continuing with the capped probes"})
        else:
            spent += r.usage.cost_usd or 0
            emit({"op": "inference.text.result", "model": MODEL, "text": r.text[:300], "usage": r.usage.model_dump(), "cost_is_estimate": True})
        r = await timed("inference.json_schema", inf.complete("Reply as JSON.", "Is 7 prime?", json_schema={
            "type": "object", "properties": {"prime": {"type": "boolean"}}, "required": ["prime"], "additionalProperties": False}))
        if r:
            spent += r.usage.cost_usd or 0
            emit({"op": "inference.json_schema.result", "text": r.text[:300], "usage": r.usage.model_dump(), "cost_is_estimate": True})

        # deliberate breakage: raw requests (all capped) to see the real status/code/header/body shape
        async def raw(op: str, body: dict, *, bearer: str | None = None) -> None:
            h = {"Authorization": f"Bearer {bearer or f'{pid}:{key}'}"}
            t = time.perf_counter()
            async with httpx.AsyncClient(base_url="https://inference.moss.dev/v1", timeout=60) as c:
                try:
                    resp = await c.post("/responses", json=body, headers=h)
                    keep = {k: v for k, v in resp.headers.items() if k.lower() in {"x-moss-request-id", "x-should-retry", "retry-after", "content-type"}}
                    emit({"op": op, "status": resp.status_code, "ms": round((time.perf_counter() - t) * 1000), "headers": keep, "body": resp.text[:600]})
                except httpx.HTTPError as e:
                    emit({"op": op, "error": type(e).__name__})

        cap = {"max_output_tokens": 16}
        await raw("break.bad_key", {"model": MODEL, "input": "hi", **cap}, bearer=f"{pid}:definitely-wrong")
        await raw("break.invalid_model", {"model": "moss/does-not-exist", "input": "hi", **cap})
        await raw("break.unknown_field", {"model": MODEL, "input": "hi", "max_tool_calls": 1, **cap})
        await raw("break.previous_response_id", {"model": MODEL, "input": "hi", "previous_response_id": "resp_x", **cap})
        await raw("break.empty_input", {"model": MODEL, "input": "", **cap})
        await raw("break.oversize_body", {"model": MODEL, "input": "x" * 5_000_000, **cap}, bearer=f"{pid}:definitely-wrong")  # bad key: never billable

        if a.with_task and spent < a.budget_usd:
            idem = f"apppilot-live-{uuid.uuid4()}"
            req = TaskRequest(kind="goal", goal="Open the page and report the main heading text. Do nothing else.", base_url=a.task_url,
                              timeout_s=60, idempotency_key=idem)
            t = await timed("tasks.create", tasks.create_task(req))
            if t:
                task_id = t.id
                emit({"op": "tasks.created", "task_id": t.id, "status": t.status.value})
                again = await timed("tasks.idempotent_replay", tasks.create_task(req))  # identical key + body: must NOT create a second task
                if again:
                    emit({"op": "tasks.idempotent_replay.result", "same_task": again.id == t.id, "task_id": again.id})
                    if again.id != t.id:
                        await timed("tasks.cancel_duplicate", tasks.cancel_task(again.id))
                done = await timed("tasks.wait", tasks.wait_for_completion(t.id, 150))
                if done:
                    spent += done.cost.amount if done.cost and done.cost.amount else 0
                    emit({"op": "tasks.result", "task_id": t.id, "status": done.status.value, "outputs": str(done.outputs)[:2000],
                          "cost": done.cost.model_dump() if done.cost else None, "error": done.error})
                    c = await timed("tasks.cancel_after_finish", tasks.cancel_task(t.id))
                    if c:
                        cancelled = True
                        emit({"op": "tasks.cancel_after_finish.result", "status": c.status.value})
                    arts = await timed("tasks.artifacts", tasks.get_artifacts(t.id))
                    emit({"op": "tasks.artifacts.result", "files": arts})
    except BaseException as e:
        emit({"op": "run.error", "error": f"{type(e).__name__}: {e}"[:400]})
        rc = 1
        raise
    finally:
        if task_id and not cancelled:  # wait failed, was interrupted or crashed: the task may still be running
            await timed("tasks.cancel_on_exit", tasks.cancel_task(task_id))
        emit({"op": "summary", "reported_spend_usd_estimate": round(spent, 6), "budget_usd": a.budget_usd, "log": log.name})
        await http.aclose()
        text = log.read_text(encoding="utf-8")
        emit({"op": "redaction_check", "contains_key": key in text, "contains_project_id": pid in text})
    return rc


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes-spend-credits", action="store_true", help="required: acknowledges this makes real, billable calls")
    ap.add_argument("--with-task", action="store_true", help="also run ONE tiny Tasks goal (the most expensive call)")
    ap.add_argument("--task-url", default="https://example.com")
    ap.add_argument("--max-task-usd", type=float, default=0.25)
    ap.add_argument("--budget-usd", type=float, default=0.5)
    args = ap.parse_args()
    if not args.yes_spend_credits:
        raise SystemExit("Refusing to run: this makes live, billable Moss calls. Re-run with --yes-spend-credits when everything else is finished.")
    if args.max_task_usd > args.budget_usd:
        raise SystemExit("--max-task-usd must not exceed --budget-usd.")
    load_env()
    sys.exit(asyncio.run(main(args)))
