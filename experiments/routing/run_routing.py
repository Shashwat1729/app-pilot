"""Run the routing arms from PROTOCOL.md. Router arms cost credits and refuse to run without --yes-spend-credits.

Run from backend/:
  .venv/Scripts/python.exe ../experiments/routing/run_routing.py --lexical
  .venv/Scripts/python.exe ../experiments/routing/run_routing.py --models moss/fastlane-1 --runs 3 --yes-spend-credits
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts"), str(HERE)]

from dataset import REQUESTS, SKILLS, TODAY  # noqa: E402

from apppilot.core.errors import ProviderUnavailable  # noqa: E402
from apppilot.inference.moss_router import SYSTEM, MossSkillRouter  # noqa: E402
from apppilot.orchestrator.service import MIN_MATCH_SCORE  # noqa: E402
from apppilot.providers.moss_http import MossHttp  # noqa: E402
from apppilot.skills.matching import Candidate, rank  # noqa: E402
from apppilot.skills.params import resolve  # noqa: E402

BY_SLUG = {s.id: s for s in SKILLS}


def lexical(request: str) -> tuple[str | None, dict[str, Any]]:
    """The selection logic of Orchestrator._plan without an embedder or router."""
    cands = [Candidate(s, s.id, s.id) for s in SKILLS]
    fractions: dict[str, float] = {}
    for r in rank(request, cands, limit=len(cands)):
        res = resolve(r.candidate.skill, request, today=TODAY)
        required = [i.name for i in r.candidate.skill.inputs if i.required]
        fractions[r.candidate.skill_slug] = 1.0 if not required else 1 - len([x for x in res.missing if x in required]) / len(required)
    ranked = rank(request, cands, input_fraction=fractions, limit=len(cands))
    best = next((r for r in ranked if not r.excluded and r.relevant and r.score >= MIN_MATCH_SCORE), None)
    if best is None:
        return None, {}
    slug = best.candidate.skill_slug
    return slug, resolve(BY_SLUG[slug], request, today=TODAY).values


def same(a: object, b: object) -> bool:
    if isinstance(a, int | float) and isinstance(b, int | float):
        return abs(float(a) - float(b)) < 1e-9
    return " ".join(str(a).casefold().split()) == " ".join(str(b).casefold().split())


def score(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in rows if not r.get("error")]
    pos = [r for r in ok if r["expected"]]
    neg = [r for r in ok if not r["expected"]]
    right = [r for r in pos if r["got"] == r["expected"]]
    want = sum(len(r["expected_args"]) for r in right)
    hit = sum(1 for r in right for k, v in r["expected_args"].items() if k in r["inputs"] and same(r["inputs"][k], v))
    lat = sorted(r["latency_ms"] for r in ok if r.get("latency_ms") is not None)
    return {"requests": len(rows), "failed_calls": len(rows) - len(ok), "right_skill": f"{len(right)}/{len(pos)}",
            "missed": sum(1 for r in pos if r["got"] is None), "wrong_skill": sum(1 for r in pos if r["got"] not in (None, r["expected"])),
            "false_accepts": f"{sum(1 for r in neg if r['got'] is not None)}/{len(neg)}",
            "inputs_exact_on_right_skill": f"{hit}/{want}",
            "extra_input_values": sum(len(set(r["inputs"]) - set(r["expected_args"])) for r in right),
            "values_rejected_by_grounding": sum(len(r.get("rejected_args") or {}) for r in ok),
            "latency_p50_ms": round(statistics.median(lat)) if lat else None,
            "latency_p90_ms": round(lat[int(0.9 * (len(lat) - 1))]) if lat else None,
            "estimated_cost_usd": round(sum(r.get("cost_usd") or 0 for r in rows), 5)}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


async def main(a: argparse.Namespace) -> int:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    log = HERE / "logs" / f"routing-{stamp}.jsonl"
    key = pid = ""
    http = None
    if a.models:
        if not a.yes_spend_credits:
            raise SystemExit("router arms cost credits: add --yes-spend-credits (nothing was sent)")
        from moss_live_concurrency import load_env
        load_env()
        pid, key = os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
        http = MossHttp(pid, key, max_retries=2)

    def emit(rec: dict[str, Any]) -> None:
        text = json.dumps(rec, default=str)
        for secret in (key, pid):
            if secret:
                text = text.replace(secret, "***")
        with log.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")

    emit({"type": "header", "at": stamp, "dataset_sha256": sha(HERE / "dataset.py"), "system_prompt_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(),
          "router_py_sha256": sha(ROOT / "backend" / "apppilot" / "inference" / "moss_router.py"), "argv": sys.argv[1:]})
    arms: list[tuple[str, str | None, int]] = [("lexical", None, 1)] if a.lexical else []
    arms += [(f"router:{m}", m, run + 1) for m in a.models for run in range(a.runs)]
    spent = 0.0
    for arm, model, run in arms:
        rows: list[dict[str, Any]] = []
        router = MossSkillRouter(http, model=model, temperature=a.temperature) if http and model else None
        consecutive_errors = 0
        for i, (request, expected, expected_args) in enumerate(REQUESTS):
            row: dict[str, Any] = {"type": "call", "arm": arm, "run": run, "i": i, "request": request, "expected": expected, "expected_args": expected_args}
            if router is None:
                row["got"], row["inputs"] = lexical(request)
            else:
                if spent >= a.cap_usd:
                    raise SystemExit(f"estimated spend {spent:.4f} reached the cap {a.cap_usd}; stopped during {arm}")
                if http:
                    http.calls.clear()  # a bounded ring buffer: indexing it by length stops working once it is full
                try:
                    route = await router.route(request, [(s.id, s) for s in SKILLS], today=TODAY)
                    consecutive_errors = 0
                    inputs = resolve(BY_SLUG[route.slug], request, today=TODAY, suggested=route.args).values if route.slug else {}
                    row.update(got=route.slug, inputs=inputs, model_args=route.args, rejected_args=route.rejected_args, reason=route.reason,
                               latency_ms=round(route.latency_ms), input_tokens=route.input_tokens, output_tokens=route.output_tokens,
                               cost_usd=route.cost_usd, request_id=route.request_id)
                    spent += route.cost_usd or 0.0
                except ProviderUnavailable as e:
                    consecutive_errors += 1
                    row.update(got=None, inputs={}, error=str(e)[:300])
                row["http"] = [{k: c[k] for k in ("status", "request_id", "retry_after")} for c in http.calls] if http else []
            rows.append(row)
            emit(row)
            if consecutive_errors >= 5:
                emit({"type": "note", "arm": arm, "note": "stopped after 5 consecutive failed calls"})
                break
        summary = {"type": "summary", "arm": arm, "run": run, **score(rows)}
        emit(summary)
        print(json.dumps(summary))
    if http:
        await http.aclose()
    print(f"estimated spend this invocation: ${spent:.4f}; log: {log}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--lexical", action="store_true")
    ap.add_argument("--models", nargs="*", default=[])
    ap.add_argument("--runs", type=int, default=1, help="repeats of each model")
    ap.add_argument("--temperature", type=float)
    ap.add_argument("--cap-usd", type=float, default=2.0)
    ap.add_argument("--yes-spend-credits", action="store_true")
    sys.exit(asyncio.run(main(ap.parse_args())))
