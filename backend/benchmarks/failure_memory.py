"""Ranking evaluation: failure memory ENABLED vs DISABLED.

SYNTHETIC by construction (no browser, no network): two near-identical skills for the same intent, where skill A has
the same run/verified counts as B but a recorded history of recurring failures on the application. For each paraphrased
request we check whether the ranker prefers the skill that does NOT keep failing. It measures the ranking mechanism, not
end-to-end task success; results are written to docs/benchmarks/results/.   Run: uv run python -m benchmarks.failure_memory
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from apppilot.skills.matching import Candidate, rank
from apppilot.skills.spec import Action, Execution, Skill, Step

REQUESTS = [
    "update the enquiry for {c}", "process the customer enquiry of {c}", "handle {c}'s enquiry", "set the enquiry status for {c}",
    "mark the enquiry from {c} as resolved", "please process enquiry {c}", "enquiry update for {c}", "close out the enquiry for {c}",
]
CUSTOMERS = ["Priya Nair", "Daniel Okafor", "Mei Chen", "Carlos Ramirez", "Fatima Hassan", "Oliver Bennett", "Aisha Khan", "Noah Larsen"]


def skill(sid: str) -> Skill:
    return Skill(id=sid, name="Process customer enquiry", description="Update an enquiry for a customer", version="1.0.0",
                 execution=Execution(steps=[Step(id="nav", action=Action.NAVIGATE, value="/x", evidence=["e"])]),
                 permissions=["browser_read"], provenance={"source": "demonstration"})


def main() -> None:
    wins = {"with_failure_memory": 0, "without_failure_memory": 0}
    total = 0
    for tmpl in REQUESTS:
        for c in CUSTOMERS:
            q = tmpl.format(c=c)
            total += 1
            for label, penalty in (("with_failure_memory", 0.6), ("without_failure_memory", 0.0)):
                a = Candidate(skill("flaky-enquiry"), "flaky-enquiry", "v_a", runs=10, verified_successes=8, failure_penalty=penalty)
                b = Candidate(skill("steady-enquiry"), "steady-enquiry", "v_b", runs=10, verified_successes=8)
                top = rank(q, [a, b])[0].candidate.skill_slug
                wins[label] += top == "steady-enquiry"
    res = {"benchmark": "failure-memory-ranking", "synthetic": True, "requests": total,
           "prefers_non_failing_skill": wins, "rate": {k: round(v / total, 3) for k, v in wins.items()},
           "note": "Equal run/verified counts; only the recorded-failure penalty differs. Without memory the choice is a tie broken by order."}
    out = Path(__file__).resolve().parents[2] / "docs" / "benchmarks" / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"failure-memory-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
