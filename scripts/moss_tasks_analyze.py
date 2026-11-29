"""Recompute the Tasks findings in experiments/moss/TASKS_RESULTS.md from the saved logs. Offline: no key, no requests.

  python scripts/moss_tasks_analyze.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

LOGS = Path(__file__).resolve().parent.parent / "experiments" / "moss" / "logs"


def ts(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def main() -> None:
    rows: list[dict[str, Any]] = []
    for path in sorted(LOGS.glob("tasks-*.jsonl")):
        rows += [json.loads(line) | {"_file": path.name} for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    finals = {r["task"]["id"]: r["task"] for r in rows if r.get("kind") == "final"}
    traces = {r["task_id"]: r["response"] for r in rows if r.get("kind") == "trace"}
    http = [r for r in rows if r.get("kind") == "http"]

    # Every task seen in any reply, with its last known state.
    tasks: dict[str, dict[str, Any]] = {}
    for r in http:
        body = r.get("response")
        if isinstance(body, dict) and body.get("object") == "task":
            tasks[body["id"]] = body
    tasks.update(finals)
    cost = [(t.get("usage") or {}).get("cost") or {} for t in tasks.values()]
    print(f"tasks: {len(tasks)}  model cost ${sum(c.get('model_usd') or 0 for c in cost):.3f}  "
          f"total ${sum(c.get('total_usd') or 0 for c in cost):.3f}")

    # Usage while running: polls are logged per label within one file.
    by_label: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r.get("kind") == "poll" and r.get("status") == "running":
            by_label[(r["_file"], r["label"])].append(r)
    never_moved = [k for k, polls in by_label.items() if all(not p.get("model_calls") and not p.get("cost_usd") for p in polls)]
    print(f"tasks with running polls: {len(by_label)}; usage zero or empty on every running poll: {len(never_moved)}")
    for key in never_moved:
        print(f"  {key[1]}: {len(by_label[key])} running polls")

    # Server clock minus client clock, bounded by created_at falling between request send and reply.
    low, high = -1e9, 1e9
    for r in http:
        body = r.get("response")
        if r["method"] == "POST" and r["path"] == "/tasks" and r["status"] == 202 and isinstance(body, dict) and not r.get("idempotent_replayed"):
            created, replied = ts(body["created_at"]), ts(r["ts"])
            low, high = max(low, created - replied), min(high, created - (replied - r["ms"] / 1000))
    print(f"server minus client clock: between {low:.3f} and {high:.3f} s")

    print("\nbrowser steps already in the trace at the last running read that showed no model calls (browser_execute only)")
    for r in rows:
        if r.get("kind") != "final" or r["task"]["id"] not in traces:
            continue
        stale = max(ts(p["ts"]) for p in by_label[(r["_file"], r["label"])] if not p.get("model_calls"))
        margins = [round(stale - e["at"], 2) for e in traces[r["task"]["id"]].get("timeline", [])
                   if e["kind"] == "tool" and e.get("text", "").startswith("browser") and e["at"] < stale]
        print(f"  {r['label']:<20} {len(margins)} step(s), logged {margins} s before that read")

    print("\nmid-run cancels (times are seconds after the cancel reply)")
    for r in http:
        if r["method"] != "POST" or not r["path"].endswith("/cancel"):
            continue
        tid = r["path"].split("/")[2]
        if tid not in traces:  # the cancel sent after a task had already finished
            continue
        replied, final, trace = ts(r["ts"]), finals[tid], traces[tid]
        browser = [round(e["at"] - replied, 1) for e in trace.get("timeline", []) if e["kind"] == "tool" and e["at"] > replied]
        print(f"  {r['label']:<20} reply {r['status']} cancel_requested={r['response'].get('cancel_requested')} -> {final['status']:<9} "
              f"ended +{ts(final['finished_at']) - replied:.1f}  output={'yes' if final.get('output') or trace.get('final_result') else 'no'}  "
              f"final cancel_requested={final.get('cancel_requested')}  browser steps after reply: {browser}")


if __name__ == "__main__":
    main()
