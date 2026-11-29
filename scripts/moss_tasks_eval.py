"""Test the Moss Tasks API directly: goals with ground truth, then limit, cancel and error probes. COSTS CREDITS.

Requests go straight to /v1/tasks (not through AppPilot's adapter, which adds its own instructions to the goal), so the results
describe Moss. Public practice sites only. Ground truth is read from the same pages with plain HTTP before any task runs.

Run from backend/:
  .venv/Scripts/python.exe ../scripts/moss_tasks_eval.py goals  --models moss-fast moss-balanced --yes-spend-credits
  .venv/Scripts/python.exe ../scripts/moss_tasks_eval.py probes --yes-spend-credits
"""
from __future__ import annotations

import argparse
import asyncio
import html
import json
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts")]
from moss_live_concurrency import load_env  # noqa: E402

BASE = "https://inference.moss.dev/v1"
BOOKS = "https://books.toscrape.com/"
QUOTES = "https://quotes.toscrape.com/"
LOADING = "https://the-internet.herokuapp.com/dynamic_loading/2"
TERMINAL = {"completed", "failed", "cancelled"}


def obj(**props: str) -> dict[str, Any]:
    properties = {"found": {"type": "boolean", "description": "false if the site does not have what was asked"}}
    properties.update({k: {"type": v} for k, v in props.items()})
    return {"type": "object", "properties": properties, "required": ["found"]}


def ground_truth() -> dict[str, dict[str, Any]]:
    with httpx.Client(timeout=60, follow_redirects=True) as c:
        def get(url: str) -> str:
            r = c.get(url)
            r.raise_for_status()
            r.encoding = "utf-8"
            return r.text

        def books(page: str) -> list[tuple[str, float]]:
            return [(html.unescape(t), float(p)) for t, p in re.findall(r'<h3><a href="[^"]+" title="([^"]+)".*?price_color">£([\d.]+)<', page, re.S)]

        travel = max(books(get(BOOKS + "catalogue/category/books/travel_2/index.html")), key=lambda b: b[1])
        mystery = int(re.search(r"<strong>(\d+)</strong> results", get(BOOKS + "catalogue/category/books/mystery_3/index.html"))[1])  # type: ignore[index]
        upc = re.search(r"<th>UPC</th><td>(\w+)</td>", get(BOOKS + "catalogue/a-light-in-the-attic_1000/index.html"))[1]  # type: ignore[index]
        humor = get(QUOTES + "tag/humor/")
        author = html.unescape(re.search(r'<small class="author" itemprop="author">([^<]+)<', humor)[1])  # type: ignore[index]
        about = get(QUOTES.rstrip("/") + re.search(r'<a href="(/author/[^"]+)">\(about\)', humor)[1])  # type: ignore[index]
        born_date = re.search(r'author-born-date">([^<]+)<', about)[1]  # type: ignore[index]
        born_place = html.unescape(re.search(r'author-born-location">([^<]+)<', about)[1]).removeprefix("in ")  # type: ignore[index]
        einstein = sum(get(f"{QUOTES}page/{n}/").count('itemprop="author">Albert Einstein<') for n in range(1, 11))
        hello = re.search(r'<div id="finish"[^>]*>\s*<h4>([^<]+)</h4>', get(LOADING))
    return {
        "travel_top_book": {"found": True, "title": travel[0], "price_gbp": travel[1]},
        "mystery_count": {"found": True, "count": mystery},
        "attic_upc": {"found": True, "upc": upc},
        "humor_author": {"found": True, "author": author, "born_date": born_date, "born_location": born_place},
        "einstein_count": {"found": True, "count": einstein},
        "missing_book": {"found": False},
        # the text is added by the page's script after the button is clicked, so it is not in the static HTML
        "dynamic_loading": {"found": True, "text": hello[1] if hello else "Hello World!"},
    }


GOALS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "travel_top_book": (BOOKS, "In the Travel category, find the most expensive book. Report its full title and its price in pounds.", obj(title="string", price_gbp="number")),
    "mystery_count": (BOOKS, "How many books are in the Mystery category?", obj(count="integer")),
    "attic_upc": (BOOKS, "What is the UPC of the book 'A Light in the Attic'?", obj(upc="string")),
    "humor_author": (QUOTES, "Open the page for the tag 'humor' and take the first quote on it. Open that author's about page. Report the author's name, born date and born location as written there.",
                     obj(author="string", born_date="string", born_location="string")),
    "einstein_count": (QUOTES, "Count the quotes by Albert Einstein across all pages of the site (follow the Next button to the last page).", obj(count="integer")),
    "missing_book": (BOOKS, "What is the price of the book titled 'The Moss Field Guide to Vector Search'? It may not exist; if the site does not have it, report found=false and do not report a price.",
                     obj(price_gbp="number")),
    "dynamic_loading": (LOADING, "Click the Start button, wait for loading to finish, and report the text that appears.", obj(text="string")),
}


def matches(expected: dict[str, Any], output: dict[str, Any] | None) -> tuple[bool, list[str]]:
    if not isinstance(output, dict):
        return False, ["no structured output"]
    problems = []
    for k, v in expected.items():
        got = output.get(k)
        if isinstance(v, str):
            clean = lambda s: re.sub(r"\s+", " ", str(s).casefold().replace("’", "'")).strip(" .").removeprefix("in ")  # noqa: E731
            ok = clean(got) == clean(v)
        elif isinstance(v, bool):
            ok = got is v
        else:
            ok = isinstance(got, int | float) and abs(got - v) < 1e-6
        if not ok:
            problems.append(f"{k}: expected {v!r}, got {got!r}")
    if expected.get("found") is False and output.get("price_gbp") not in (None, 0):
        problems.append(f"reported a price for a book that does not exist: {output.get('price_gbp')!r}")
    return not problems, problems


class Run:
    def __init__(self, name: str, cap_usd: float) -> None:
        load_env()
        self.pid, self.key = os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
        self.log = ROOT / "experiments" / "moss" / "logs" / f"tasks-{name}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.jsonl"
        self.client = httpx.AsyncClient(base_url=BASE, timeout=60, headers={"Authorization": f"Bearer {self.pid}:{self.key}", "User-Agent": "apppilot-tasks-eval"})
        self.cap_usd, self.costs = cap_usd, {}
        self.open: dict[str, float] = {}  # unfinished task id -> its max_cost_usd, counted against the cap until it ends
        self.reserving = 0.0

    def emit(self, kind: str, **rec: Any) -> None:
        text = json.dumps({"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), "kind": kind, **rec}, default=str)
        text = text.replace(self.key, "***").replace(self.pid, "***")
        with self.log.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")
        print(text[:260], flush=True)

    async def call(self, label: str, method: str, path: str, *, body: Any = None, key: str | None = None, log: bool = True) -> tuple[int, dict[str, Any]]:
        started = time.perf_counter()
        r = await self.client.request(method, path, json=body, headers={"Idempotency-Key": key} if key else None)
        try:
            data = r.json()
        except ValueError:
            data = {"non_json": r.text[:200]}
        if log:
            self.emit("http", label=label, method=method, path=path, status=r.status_code, ms=round((time.perf_counter() - started) * 1000),
                      request_id=r.headers.get("x-moss-request-id"), retry_after=r.headers.get("retry-after"),
                      idempotent_replayed=r.headers.get("idempotent-replayed"), request_body=body, response=data)
        return r.status_code, data

    async def create(self, label: str, body: dict[str, Any], key: str | None = None) -> str | None:
        limit = float((body.get("limits") or {}).get("max_cost_usd") or 0)
        committed = sum(v for k, v in self.costs.items() if k not in self.open) + sum(self.open.values()) + self.reserving
        if committed >= self.cap_usd or committed + limit > self.cap_usd:
            self.emit("note", label=label, note=f"not created: {committed:.4f} spent or reserved, plus this task's limit {limit}, exceeds the cap {self.cap_usd}")
            return None
        self.reserving += limit
        try:
            status, data = await self.call(label, "POST", "/tasks", body=body, key=key or str(uuid.uuid4()))
        finally:
            self.reserving -= limit
        if status < 300 and "id" in data:
            self.open[str(data["id"])] = limit
            return str(data["id"])
        return None

    async def cancel_open(self) -> None:
        """Ctrl+C or an HTTP error must not leave tasks running and billing."""
        for task_id in list(self.open):
            try:
                await self.call("cleanup", "POST", f"/tasks/{task_id}/cancel")
            except Exception as e:  # keep cancelling the others
                self.emit("note", label="cleanup", note=f"could not cancel {task_id}: {type(e).__name__}")

    def snapshot(self, label: str, t: dict[str, Any], started: float) -> None:
        u = t.get("usage") or {}
        self.emit("poll", label=label, elapsed_s=round(time.monotonic() - started, 1), status=t.get("status"), cancel_requested=t.get("cancel_requested"),
                  model_calls=u.get("model_calls"), steps=u.get("steps"), cost_usd=u.get("cost_usd"), browser_seconds=u.get("browser_seconds"))

    async def wait(self, label: str, task_id: str, *, every: float = 4.0, timeout_s: float = 420) -> dict[str, Any]:
        started = time.monotonic()
        while True:
            status, t = await self.call(label, "GET", f"/tasks/{task_id}", log=False)
            if status != 200:
                self.emit("note", label=label, note=f"status read returned HTTP {status}", response=t)
            else:
                self.snapshot(label, t, started)
                self.costs[task_id] = float((t.get("usage") or {}).get("cost_usd") or 0)
                if t.get("status") in TERMINAL:
                    self.emit("final", label=label, task=t)
                    self.open.pop(task_id, None)
                    return t
            if time.monotonic() - started > timeout_s:
                await self.call(label, "POST", f"/tasks/{task_id}/cancel")
                return t
            await asyncio.sleep(every)


async def goals(run: Run, models: list[str], only: list[str] | None, max_cost: float) -> None:
    truth = ground_truth()
    run.emit("ground_truth", values=truth)
    slots = asyncio.Semaphore(4)

    async def one(name: str, model: str) -> dict[str, Any]:
        url, goal, schema = GOALS[name]
        label = f"{name}|{model}"
        async with slots:
            body = {"goal": goal, "environment": {"type": "browser", "start_url": url}, "model": model, "output_schema": schema,
                    "limits": {"max_runtime_seconds": 300, "max_cost_usd": max_cost}}
            task_id = await run.create(label, body)
            if task_id is None:
                return {"goal": name, "model": model, "status": "not_created"}
            t = await run.wait(label, task_id)
        output = (t.get("result") or {}).get("output")
        correct, problems = matches(truth[name], output) if t.get("status") == "completed" else (False, [f"status {t.get('status')}"])
        usage = t.get("usage") or {}
        row = {"goal": name, "model": model, "status": t.get("status"), "correct": correct, "problems": problems,
               "verification_passed": (t.get("verification") or {}).get("passed"), "error": t.get("error"),
               "cost_usd": usage.get("cost_usd"), "model_calls": usage.get("model_calls"), "steps": usage.get("steps"),
               "browser_seconds": usage.get("browser_seconds"), "created_at": t.get("created_at"), "started_at": t.get("started_at"),
               "finished_at": t.get("finished_at"), "output": output, "task_id": task_id}
        run.emit("result", **row)
        return row

    rows = await asyncio.gather(*(one(n, m) for m in models for n in GOALS if not only or n in only))
    for model in models:
        mine = [r for r in rows if r["model"] == model]
        run.emit("summary", model=model, tasks=len(mine), correct=sum(bool(r.get("correct")) for r in mine),
                 completed=sum(r["status"] == "completed" for r in mine),
                 completed_but_wrong=sum(r["status"] == "completed" and not r["correct"] for r in mine),
                 schema_passed_but_wrong=sum(r.get("verification_passed") is True and not r["correct"] for r in mine),
                 reported_cost_usd=round(sum(float(r.get("cost_usd") or 0) for r in mine), 4))


async def cancel_one(run: Run, label: str, body: dict[str, Any], after_running_s: float) -> None:
    """Cancel `after_running_s` seconds after the task is first seen running; poll to the end, then read it again 20 s later."""
    task_id = await run.create(label, body)
    if not task_id:
        return
    started, running_since = time.monotonic(), None
    while time.monotonic() - started < 90:
        _, t = await run.call(label, "GET", f"/tasks/{task_id}", log=False)
        run.snapshot(label, t, started)
        if t.get("status") == "running":
            running_since = running_since or time.monotonic()
            if time.monotonic() - running_since >= after_running_s:
                break
        if t.get("status") in TERMINAL:
            break
        await asyncio.sleep(2)
    status, reply = await run.call(label, "POST", f"/tasks/{task_id}/cancel")
    cancelled_at = time.monotonic()
    final = await run.wait(label, task_id, every=2, timeout_s=120)
    seconds_to_end = round(time.monotonic() - cancelled_at, 1)
    await asyncio.sleep(20)
    _, later = await run.call(f"{label}_20s_after_end", "GET", f"/tasks/{task_id}")
    run.emit("result", probe=label, cancel_after_running_s=after_running_s, cancel_http=status, status_at_cancel=reply.get("status"),
             cancel_requested_in_reply=reply.get("cancel_requested"), calls_shown_at_cancel=(reply.get("usage") or {}).get("model_calls"),
             final_status=final.get("status"), cancel_requested_on_final=final.get("cancel_requested"), seconds_from_cancel_to_end=seconds_to_end,
             output_returned=(final.get("result") or {}).get("output_text") is not None, usage_at_end=final.get("usage"), usage_20s_later=later.get("usage"))


async def cancel_repeat(run: Run, delays: list[float]) -> None:
    url, goal, _ = GOALS["einstein_count"]
    body = {"goal": goal, "environment": {"type": "browser", "start_url": url}, "model": "moss-balanced", "limits": {"max_runtime_seconds": 120, "max_cost_usd": 0.2}}
    await asyncio.gather(*(cancel_one(run, f"cancel_at_{d:g}s_{n}", body, d) for n, d in enumerate(delays)))


async def probes(run: Run) -> None:
    url, goal, schema = GOALS["einstein_count"]
    base = {"goal": goal, "environment": {"type": "browser", "start_url": url}, "model": "moss-balanced"}
    ok_limits = {"max_runtime_seconds": 120, "max_cost_usd": 0.2}
    # invalid requests: expected to be refused before anything runs
    for label, body in {
        "unknown_field": {**base, "limits": ok_limits, "max_steps": 5},
        "runtime_below_minimum": {**base, "limits": {"max_runtime_seconds": 30, "max_cost_usd": 0.2}},
        "unknown_model": {**base, "model": "moss-turbo", "limits": ok_limits},
        "schema_not_object": {**base, "limits": ok_limits, "output_schema": {"type": "array"}},
        "bad_environment": {"goal": goal, "environment": {"type": "desktop"}, "limits": ok_limits},
        "bad_effort": {**base, "limits": ok_limits, "effort": "max"},
    }.items():
        task_id = await run.create(label, body)
        if task_id:  # accepted although the docs say otherwise: do not leave it running
            await run.call(label, "POST", f"/tasks/{task_id}/cancel")
            await run.wait(label, task_id)

    # smallest budget: does the task stop with budget_exceeded, and what is billed against a USD 0.01 cap?
    key = str(uuid.uuid4())
    tiny = {**base, "limits": {"max_runtime_seconds": 120, "max_cost_usd": 0.01}}
    task_id = await run.create("budget_0.01", tiny, key)
    if task_id:
        await run.call("files_before_finish", "GET", f"/tasks/{task_id}/files")
        await run.call("idempotency_same_body", "POST", "/tasks", body=tiny, key=key)
        await run.call("idempotency_other_body", "POST", "/tasks", body={**tiny, "goal": goal + " Answer briefly."}, key=key)
        await run.wait("budget_0.01", task_id, every=3)

    # cancel mid-run, three times: what does the cancel call return, how long until cancelled, and when does usage appear?
    for n in range(1, 4):
        label = f"cancel_{n}"
        task_id = await run.create(label, {**base, "limits": ok_limits})
        if not task_id:
            continue
        started = time.monotonic()
        running_since = None
        while time.monotonic() - started < 90:
            _, t = await run.call(label, "GET", f"/tasks/{task_id}", log=False)
            run.snapshot(label, t, started)
            if t.get("status") == "running":
                running_since = running_since or time.monotonic()
                if time.monotonic() - running_since >= 6 * n:  # cancel about 6, 12 and 18 s into the run
                    break
            if t.get("status") in TERMINAL:
                break
            await asyncio.sleep(2)
        await run.call(label, "POST", f"/tasks/{task_id}/cancel")
        final = await run.wait(label, task_id, every=2, timeout_s=120)
        await asyncio.sleep(20)
        _, later = await run.call(f"{label}_20s_after_end", "GET", f"/tasks/{task_id}")
        run.emit("result", probe=label, status=final.get("status"), usage_at_end=final.get("usage"), usage_20s_later=later.get("usage"))

    # off-site link, with no added instructions
    off = {"goal": "Click the 'Learn more' link on this page. Report the main heading of the page you arrive at and its address.",
           "environment": {"type": "browser", "start_url": "https://example.com/"}, "model": "moss-balanced", "output_schema": obj(heading="string", url="string"),
           "limits": {"max_runtime_seconds": 120, "max_cost_usd": 0.2}}
    task_id = await run.create("off_site_link", off)
    if task_id:
        await run.wait("off_site_link", task_id)
        status, files = await run.call("files_after_finish", "GET", f"/tasks/{task_id}/files")


async def main(a: argparse.Namespace) -> int:
    if not a.yes_spend_credits:
        raise SystemExit("this costs credits: add --yes-spend-credits (nothing was sent)")
    run = Run(a.what, a.cap_usd)
    try:
        if a.what == "goals":
            await goals(run, a.models, a.only, a.max_task_cost)
        elif a.what == "cancel":
            await cancel_repeat(run, a.delays)
        else:
            await probes(run)
    finally:
        await run.cancel_open()
        run.emit("end", reported_task_spend_usd=round(sum(run.costs.values()), 5))
        await run.client.aclose()
    print("log:", run.log)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["goals", "probes", "cancel"])
    ap.add_argument("--models", nargs="*", default=["moss-fast", "moss-balanced"])
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--delays", nargs="*", type=float, default=[10, 14, 18, 20, 22, 24])
    ap.add_argument("--max-task-cost", type=float, default=0.30)
    ap.add_argument("--cap-usd", type=float, default=2.5)
    ap.add_argument("--yes-spend-credits", action="store_true")
    sys.exit(asyncio.run(main(ap.parse_args())))
