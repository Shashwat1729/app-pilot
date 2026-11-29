"""Deterministic, evidence-linked skill extraction from a trace.

Rules (ADR-004):
* every step is derived from a recorded, successful trace event and cites its id;
* nothing is inferred that was not observed (no LLM step invention);
* values typed/selected by the user become parameters; the literal demo value is kept as evidence
  and as the default test input;
* verification checks are derived only from observed after-states.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from apppilot.core.util import new_id
from apppilot.observation.recorder import slugify
from apppilot.security.risk import classify
from apppilot.skills.risk import id_floor
from apppilot.skills.spec import (
    Action,
    AppRef,
    Check,
    Execution,
    InputSpec,
    OutputSpec,
    Provenance,
    Skill,
    Step,
    TestScenario,
    Verification,
)
from apppilot.skills.validation import required_permissions
from apppilot.traces.schema import Trace, TraceEvent

TEXT_ENTRY_ROLES = {"textbox", "searchbox", "combobox", "spinbutton"}


@dataclass
class ExtractionReport:
    kept_events: list[str] = field(default_factory=list)
    dropped: list[dict[str, str]] = field(default_factory=list)
    parameters: list[dict[str, Any]] = field(default_factory=list)
    decision_points: list[dict[str, Any]] = field(default_factory=list)
    evidence_coverage: float = 0.0
    warnings: list[str] = field(default_factory=list)


@dataclass
class ExtractionOptions:
    skill_id: str
    name: str
    description: str = ""
    application_id: str | None = None
    author: str = "local-user"
    param_names: dict[str, str] = field(default_factory=dict)  # control label → parameter name
    intent_phrases: list[str] = field(default_factory=list)
    keep_defaults: bool = True


def _same_target(a: TraceEvent, b: TraceEvent) -> bool:
    return bool(a.action and b.action and a.action.target and a.action.target == b.action.target)


def _clean(trace: Trace, rep: ExtractionReport) -> list[TraceEvent]:
    evs = [e for e in trace.events if e.action is not None]
    out: list[TraceEvent] = []
    for i, e in enumerate(evs):
        a = e.action
        assert a is not None
        if e.result and not e.result.success:
            rep.dropped.append({"event": e.id, "reason": "failed action (not evidence of a working step)"})
            continue
        nxt = evs[i + 1] if i + 1 < len(evs) else None
        # focus click on a text-entry control immediately followed by fill/select on it
        if a.type == Action.CLICK and a.target and a.target.role in TEXT_ENTRY_ROLES and nxt and _same_target(e, nxt):
            rep.dropped.append({"event": e.id, "reason": "focus click preceding entry"})
            continue
        # successive fills on the same control: only the last value matters
        if a.type == Action.FILL and nxt and nxt.action and nxt.action.type == Action.FILL and _same_target(e, nxt):
            rep.dropped.append({"event": e.id, "reason": "superseded by later fill"})
            continue
        # repeated identical click without navigation (double click noise)
        if out and out[-1].action and a.type == Action.CLICK and out[-1].action.type == Action.CLICK \
                and _same_target(out[-1], e) and e.before and out[-1].after and e.before.url == out[-1].after.url \
                and (e.ts - out[-1].ts).total_seconds() < 0.5:
            rep.dropped.append({"event": e.id, "reason": "duplicate click"})
            continue
        out.append(e)
    return out


def _param_name(label: str, opts: ExtractionOptions, taken: set[str]) -> str:
    base = opts.param_names.get(label) or slugify(label)
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name


def _origin_relative(url: str) -> str:
    u = urlparse(url)
    return u.path + (f"?{u.query}" if u.query else "") if u.scheme else url


def extract_skill(trace: Trace, opts: ExtractionOptions) -> tuple[Skill, ExtractionReport]:
    rep = ExtractionReport()
    events = _clean(trace, rep)
    steps: list[Step] = []
    inputs: list[InputSpec] = []
    outputs: list[OutputSpec] = []
    demo_inputs: dict[str, Any] = {}
    demo_outputs: dict[str, Any] = {}
    value_to_param: dict[str, str] = {}  # literal demo value (lower) → param name
    taken: set[str] = set()

    for e in events:
        a = e.action
        assert a is not None
        rep.kept_events.append(e.id)
        sid_base = f"{a.type.value}_{len(steps) + 1}"
        label = (a.accessible_name or (a.target.label if a.target else None) or (a.target.name if a.target else None)
                 or (a.target.text if a.target else None) or (a.target.test_id.replace("-", " ").replace("_", " ") if a.target and a.target.test_id else None) or a.type.value)
        risk, irrev = classify(a.type, a.accessible_name or a.element_text or label, input_type=a.input_type)
        if a.target:  # same floor the validator enforces, so a learnable demo is never rejected by its own validation
            f2, i2 = id_floor(a.type, " ".join(z for z in (a.target.test_id, a.target.css) if z))
            if f2.rank > risk.rank:
                risk = f2
            irrev = irrev or i2
        tgt = a.target.model_copy() if a.target else None
        value: str | None = a.value

        if a.type == Action.NAVIGATE:
            value = _origin_relative(a.value or "")
            tgt = None
        elif a.type in {Action.FILL, Action.SELECT}:
            if a.value_redacted:
                pname = _param_name(label, opts, taken)
                taken.add(pname)
                inputs.append(InputSpec(name=pname, type="string", required=True, description=f"Sensitive value for '{label}' (never stored)", sensitive=True))
                value = "{{" + pname + "}}"
                rep.warnings.append(f"'{label}' is sensitive; its value must be supplied at run time")
            else:
                lit = a.value or ""
                key = lit.strip().lower()
                if a.type == Action.FILL and key in value_to_param:
                    pname = value_to_param[key]
                else:
                    pname = _param_name(label, opts, taken)
                    taken.add(pname)
                    if a.type == Action.SELECT and a.options:
                        inputs.append(InputSpec(name=pname, type="enum", enum=a.options, required=True,
                                                description=f"Choice for '{label}'", derived_from_demo=lit,
                                                aliases=[label.lower()]))
                        rep.decision_points.append({"event": e.id, "parameter": pname, "options": a.options, "demonstrated": lit})
                    else:
                        inputs.append(InputSpec(name=pname, type="string", required=bool(lit), description=f"Value for '{label}'",
                                                derived_from_demo=lit, aliases=[label.lower()], default=None if lit else ""))
                    value_to_param[key] = pname
                    demo_inputs[pname] = lit
                value = "{{" + pname + "}}"
                rep.parameters.append({"name": pname, "label": label, "demo_value": a.value, "event": e.id})
        elif a.type in {Action.EXTRACT_TEXT, Action.EXTRACT_TABLE}:
            oname = a.output_name or slugify(label)
            n = 2
            base = oname
            while oname in {o.name for o in outputs}:
                oname, n = f"{base}_{n}", n + 1
            outputs.append(OutputSpec(name=oname, type="string" if a.type == Action.EXTRACT_TEXT else "array",
                                      description=f"Captured from '{label}' during demonstration"))
            demo_outputs[oname] = a.value if a.type == Action.EXTRACT_TEXT else None
            steps.append(Step(id=sid_base, action=a.type, target=tgt, output=oname, evidence=[e.id], note=f"captured: {label}"))
            continue
        elif a.type == Action.PRESS:
            pass

        # generalise entity names in targets: if a click target's name/text contains a demo value, template it
        if tgt is not None and a.type == Action.CLICK:
            for lit_key, pname in value_to_param.items():
                if len(lit_key) < 3:  # one- and two-character demo values would corrupt unrelated words ("Save" -> "S{{x}}ve")
                    continue
                for fld in ("name", "text", "label"):
                    cur = getattr(tgt, fld)
                    mt = re.search(r"(?<![\w{])" + re.escape(lit_key) + r"(?![\w}])", cur, re.I) if cur else None
                    if cur and mt:
                        setattr(tgt, fld, cur[:mt.start()] + "{{" + pname + "}}" + cur[mt.end():])
                        rep.parameters.append({"name": pname, "label": "target:" + fld, "demo_value": cur, "event": e.id})

        steps.append(Step(id=sid_base, action=a.type, target=tgt, value=value, risk=risk, irreversible=irrev,
                          evidence=[e.id], note=a.accessible_name or ""))

    # ---- verification checks derived strictly from observed after-states ------------------------
    checks: list[Check] = []
    for o in outputs:
        checks.append(Check(id=f"{o.name}_present", kind="output_present", params={"output": o.name},
                            description=f"'{o.name}' was extracted and is non-empty"))
    last_mut = max((i for i, e in enumerate(events) if e.action and e.action.type == Action.CLICK
                    and classify(e.action.type, e.action.accessible_name or e.action.element_text)[0].rank >= 1), default=None)
    if last_mut is not None:
        ev = events[last_mut]
        after_ids = (ev.after.state.get("testids") if ev.after else None) or {}
        before_ids = {}
        # compare with the most recent earlier observation that has testids
        for prev in reversed(events[:last_mut]):
            if prev.after and prev.after.state.get("testids"):
                before_ids = prev.after.state["testids"]
                break
        used: set[str] = set()
        for tid, text in after_ids.items():
            for lit, pname in value_to_param.items():
                if lit and text.strip().lower() == lit and tid not in used and any(i.name == pname for i in inputs):
                    # Exact match on purpose (ADR-012): a looser `contains` check could pass on "Not escalated".
                    mode = "equals"
                    checks.append(Check(id=f"{slugify(tid)}_matches_{pname}", kind="element_text",
                                        params={"test_id": tid, mode: "{{" + pname + "}}", "ignore_case": True},
                                        description=f"after saving, '{tid}' shows the requested {pname}"))
                    used.add(tid)
        for tid in after_ids:
            if tid not in before_ids and tid not in used and tid in {"flash"}:
                checks.append(Check(id=f"{slugify(tid)}_shown", kind="element_exists", params={"test_id": tid}, mandatory=False,
                                    description="application showed a confirmation"))
        # free-text note entered: should appear in the page text afterwards
        for i in inputs:
            if i.type == "string" and not i.sensitive and i.derived_from_demo and len(i.derived_from_demo) > 3:
                txt = (ev.after.text_excerpt or "") if ev.after else ""
                if i.derived_from_demo in txt:
                    checks.append(Check(id=f"{i.name}_visible", kind="text_contains", params={"value": "{{" + i.name + "}}"},
                                        description=f"'{i.name}' appears on the result page"))


    covered = sum(1 for s in steps if s.evidence)
    rep.evidence_coverage = covered / len(steps) if steps else 0.0
    rep.parameters = _dedupe(rep.parameters)

    skill = Skill(
        id=opts.skill_id, name=opts.name, description=opts.description or trace.intent,
        author=opts.author, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        intent_phrases=opts.intent_phrases or ([trace.intent] if trace.intent else []),
        applications=[AppRef(id=opts.application_id)] if opts.application_id else [],
        inputs=inputs, execution=Execution(strategy="deterministic", steps=steps),
        expected_outputs=outputs, verification=Verification(mode="all", checks=checks),
        provenance=Provenance(source={"browser_demo": "demonstration", "guided": "guided", "execution": "execution"}[trace.source],
                              demonstration_id=trace.id, trace_hash=trace.content_hash(), evidence_coverage=rep.evidence_coverage),
        tests=[TestScenario(id="demonstration_replay", description="Replay with the exact values from the demonstration",
                            inputs=demo_inputs, expected_outputs={k: v for k, v in demo_outputs.items() if v is not None},
                            origin="demonstration")],
    )
    skill.permissions = sorted(required_permissions(skill))
    return skill, rep


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    out = []
    for it in items:
        k = (it["name"], it["label"])
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out


def suggest_id(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (s or new_id("skill-"))[:60]
