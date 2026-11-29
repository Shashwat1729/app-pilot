"""Skill-matching evaluation on the labelled request dataset in datasets/ (no browser, no network, no keys).

Dataset: datasets/skill_library.json (6 skills) + datasets/skill_matching_tasks.jsonl (36 positive paraphrases, 10 off-topic
negatives, 5 ambiguous). Hand-authored by the project, so it measures the ranking mechanism on clean synthetic requests, NOT
real-world accuracy. Metrics: top-1 accuracy and MRR on positives, negative rejection (no `relevant` candidate), and for
ambiguous requests whether the top result is at least an acceptable skill.   Run: uv run python -m benchmarks.matching_dataset
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from apppilot.skills.matching import Candidate, rank
from apppilot.skills.spec import Action, AppRef, Execution, Skill, Step

ROOT = Path(__file__).resolve().parents[2]


def load_candidates() -> list[Candidate]:
    lib = json.loads((ROOT / "datasets" / "skill_library.json").read_text(encoding="utf-8"))
    out = []
    for slug, d in lib.items():
        s = Skill(id=slug, name=d["name"], description=d["description"], version="1.0.0", intent_phrases=d["intent_phrases"],
                  applications=[AppRef(id=d["application"])],
                  execution=Execution(steps=[Step(id="nav", action=Action.NAVIGATE, value="/x", evidence=["e"])]),
                  permissions=["browser_read"], provenance={"source": "demonstration"})
        out.append(Candidate(s, slug, f"v_{slug}", runs=5, verified_successes=5))
    return out


def evaluate() -> dict:
    cands = load_candidates()
    rows = [json.loads(line) for line in (ROOT / "datasets" / "skill_matching_tasks.jsonl").read_text(encoding="utf-8").splitlines() if line]
    pos = neg = amb = pos_ok = neg_ok = amb_ok = 0
    rr = 0.0
    failures = []
    for r in rows:
        res = rank(r["request"], cands)
        rel = [x for x in res if x.relevant and x.excluded is None]
        if r["kind"] == "positive":
            pos += 1
            order = [x.candidate.skill_slug for x in rel]
            if order and order[0] == r["expected_skill"]:
                pos_ok += 1
            else:
                failures.append({"id": r["id"], "request": r["request"], "expected": r["expected_skill"], "got": order[:3]})
            rr += 1 / (order.index(r["expected_skill"]) + 1) if r["expected_skill"] in order else 0
        elif r["kind"] == "negative":
            neg += 1
            if not rel:
                neg_ok += 1
            else:
                failures.append({"id": r["id"], "request": r["request"], "expected": None, "got": [x.candidate.skill_slug for x in rel[:3]]})
        else:
            amb += 1
            if rel and rel[0].candidate.skill_slug in r["acceptable_skills"]:
                amb_ok += 1
    return {"benchmark": "skill-matching-dataset", "synthetic_authored_dataset": True, "matching": "lexical (BM25+trigram), no embedder",
            "positives": pos, "top1_accuracy": round(pos_ok / pos, 3), "mrr": round(rr / pos, 3),
            "negatives": neg, "negative_rejection": round(neg_ok / neg, 3),
            "ambiguous": amb, "ambiguous_top_acceptable": round(amb_ok / amb, 3), "failures": failures}


if __name__ == "__main__":
    res = evaluate()
    out = ROOT / "docs" / "benchmarks" / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"matching-dataset-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))
