"""Replay the arguments in the saved routing logs through the CURRENT argument check and report what would change.
Offline: no key, no requests. The published runs used an earlier, looser check.

  .venv/Scripts/python.exe ../experiments/routing/rescore.py     (from backend/)
"""
# ruff: noqa: I001  -- run_routing must be imported first: it sets the import path
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from apppilot.inference.moss_router import ground_args
from apppilot.skills.params import resolve
from dataset import REQUESTS, TODAY
from run_routing import BY_SLUG, score  # sets up the import path


def main() -> None:
    total = changed = 0
    for path in sorted((Path(__file__).resolve().parent / "logs").glob("routing-*.jsonl")):
        groups: dict[tuple[str, int], list[tuple[dict[str, Any], dict[str, Any]]]] = defaultdict(list)
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("type") != "call":
                continue
            request, new = REQUESTS[row["i"]][0], dict(row)
            if not row["arm"].startswith("router:"):
                from run_routing import lexical
                new["got"], new["inputs"] = lexical(request)
            elif row.get("got"):
                proposed = {**(row.get("model_args") or {}), **(row.get("rejected_args") or {})}
                kept, rejected = ground_args(BY_SLUG[row["got"]], proposed, request, TODAY)
                new.update(rejected_args=rejected, inputs=resolve(BY_SLUG[row["got"]], request, today=TODAY, suggested=kept).values)
            total += 1
            if (new.get("inputs"), new.get("got")) != (row.get("inputs"), row.get("got")):
                changed += 1
                print(f"  {row['arm']} run {row['run']} #{row['i']}: {row.get('inputs')} -> {new.get('inputs')}")
            groups[(row["arm"], row["run"])].append((row, new))
        for (arm, run), pairs in groups.items():
            before, after = score([a for a, _ in pairs]), score([b for _, b in pairs])
            keys = ("right_skill", "false_accepts", "inputs_exact_on_right_skill", "extra_input_values")
            diff = {k: f"{before[k]} -> {after[k]}" for k in keys if before[k] != after[k]}
            if diff:
                print(f"{path.name} {arm} run {run}: {diff}")
    print(f"{total} logged rows replayed; {changed} with a different result under the current check")


if __name__ == "__main__":
    main()
