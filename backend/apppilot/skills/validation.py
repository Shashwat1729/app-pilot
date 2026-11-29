"""Semantic validation beyond what the Pydantic schema enforces."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from apppilot.skills.risk import HIGH_RE, id_floor
from apppilot.skills.spec import (
    APP_VERSION,
    PERMISSIONS,
    READ_ONLY_ACTIONS,
    SCHEMA_VERSION,
    Action,
    Risk,
    Skill,
    referenced_templates,
)


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def required_permissions(skill: Skill) -> set[str]:
    perms = {"browser_read"}
    for s in skill.execution.steps:
        if s.action not in READ_ONLY_ACTIONS:
            perms.add("browser_write")
        if s.risk == Risk.HIGH or s.irreversible:
            perms.add("browser_submit")
    return perms


def _ver(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", v)[:3])


def version_in_range(version: str, rng: str) -> bool:
    """'*' or a single comparator such as '>=1.2'. An unparseable range never matches (fail closed)."""
    if rng.strip() in {"", "*"}:
        return True
    m = re.fullmatch(r"\s*(>=|<=|==|>|<)?\s*(\d+(?:\.\d+){0,2})\s*", rng)
    if not m:
        return False
    op, want, have = m.group(1) or "==", _ver(m.group(2)), _ver(version)
    if op == "==":
        have = have[: len(want)]
    return {">=": have >= want, "<=": have <= want, "==": have == want, ">": have > want, "<": have < want}[op]


def _check_compatibility(skill: Skill, r: ValidationReport) -> None:
    c = skill.compatibility
    if _ver(c.schema_version)[:1] != _ver(SCHEMA_VERSION)[:1]:
        r.errors.append(f"skill schema {c.schema_version} is not supported (this platform reads schema {SCHEMA_VERSION}.x)")
    m = re.fullmatch(r"\s*(>=|<=|==|>|<)?\s*(\d+(?:\.\d+){0,2})\s*", c.apppilot)
    if not m:
        r.errors.append(f"compatibility.apppilot '{c.apppilot}' is not a version range (e.g. '>=0.1')")
    else:
        op, want, have = m.group(1) or "==", _ver(m.group(2)), _ver(APP_VERSION)
        have = have[: len(want)] if op == "==" else have
        ok = {">=": have >= want, "<=": have <= want, "==": have == want, ">": have > want, "<": have < want}[op]
        if not ok:
            r.errors.append(f"skill requires AppPilot {c.apppilot} but this is {APP_VERSION}")
    for d in skill.dependencies:
        if d.skill_id in {skill.id, skill.slug if hasattr(skill, "slug") else skill.id}:
            r.errors.append("a skill cannot depend on itself")


def validate_skill(skill: Skill) -> ValidationReport:
    r = ValidationReport()
    steps = skill.execution.steps
    if not steps:
        r.errors.append("skill has no steps")
    ids = [s.id for s in steps]
    if len(ids) != len(set(ids)):
        r.errors.append("duplicate step ids")

    _check_compatibility(skill, r)
    input_names = {i.name for i in skill.inputs}
    if len(input_names) != len(skill.inputs):
        r.errors.append("duplicate input names")
    defined: set[str] = set(input_names)
    produced: set[str] = set()
    used_inputs: set[str] = set()

    for s in steps:
        refs = referenced_templates(s.value)
        if s.target:
            for v in s.target.model_dump(exclude_none=True).values():
                if isinstance(v, str):
                    refs |= referenced_templates(v)
        for ref in refs:
            if ref not in defined:
                r.errors.append(f"step '{s.id}' references undefined variable '{ref}'")
            if ref in input_names:
                used_inputs.add(ref)
        if s.output:
            produced.add(s.output)
            defined.add(s.output)
        if s.action not in READ_ONLY_ACTIONS and s.risk == Risk.LOW and s.irreversible:
            r.errors.append(f"step '{s.id}' is irreversible but risk=LOW")
        # Navigation is read-only for a browser, but GET-style endpoints can delete or send. Make the author say so.
        if (s.action == Action.NAVIGATE and s.value and HIGH_RE.search(re.sub(r"[_\-/.=&?]", " ", (lambda u: u.path + " " + u.query)(urlparse(s.value))))
                and s.risk.rank < Risk.HIGH.rank):
                r.errors.append(f"step '{s.id}' navigates to a URL that looks destructive ('{s.value}') but declares risk {s.risk.value}")
        if s.action not in READ_ONLY_ACTIONS:
            # A skill may not declare less risk than ANY of its target descriptors imply (imported/edited skills are untrusted).
            from apppilot.skills.risk import classify
            t = s.target
            # Human-readable descriptors decide; test_id/css are only consulted when nothing readable names the target
            # (otherwise 'nav-order-list' would turn a harmless link into a HIGH-risk step).
            readable = [x for x in ((t.name, t.text, t.label) if t else ()) if x]
            text = " ".join(readable or [x for x in ((t.test_id, t.css) if t else ()) if x])
            text = re.sub(r"[_\-]", " ", text)
            floor, floor_irrev = classify(s.action, text)
            id_text = " ".join(x for x in ((t.test_id, t.css) if t else ()) if x)
            f2, i2 = id_floor(s.action, id_text)  # locate() tries test_id first, so it can reach a different control than the text says
            if f2.rank > floor.rank:
                floor = f2
            floor_irrev = floor_irrev or i2
            if s.risk.rank < floor.rank:
                r.errors.append(f"step '{s.id}' declares risk {s.risk.value} but its target implies at least {floor.value}")
            if floor_irrev and not s.irreversible:
                r.errors.append(f"step '{s.id}' looks irreversible from its target text but is not marked irreversible")
        if s.postcondition is not None and s.postcondition.kind not in {"url_matches", "text_contains"}:
            r.errors.append(f"step '{s.id}': postcondition kind '{s.postcondition.kind}' is not supported at run time (use url_matches or text_contains)")
        if s.irreversible and s.optional:
            r.errors.append(f"step '{s.id}': irreversible steps cannot be optional")
        if not s.evidence and skill.provenance.source in {"demonstration", "guided", "execution"}:
            r.errors.append(f"step '{s.id}' has no trace evidence (steps may not be invented)")

    unknown_pre = sorted(set(skill.prerequisites) - {"browser_available"})
    if unknown_pre:
        r.errors.append(f"unknown prerequisites {unknown_pre}; only 'browser_available' is defined")

    for i in skill.inputs:
        if i.name not in used_inputs and not any(
            i.name in referenced_templates(c.params.get("value", ""))
            or i.name in referenced_templates(str(c.params))
            for c in skill.verification.checks
        ):
            r.warnings.append(f"input '{i.name}' is never used")
        if i.required and i.default is not None:
            r.warnings.append(f"input '{i.name}' is required but has a default")

    for o in skill.expected_outputs:
        if o.required and o.name not in produced:
            r.errors.append(f"expected output '{o.name}' is never produced by a step")

    for p in skill.permissions:
        if p not in PERMISSIONS:
            r.errors.append(f"unknown permission '{p}'")
    missing = required_permissions(skill) - set(skill.permissions)
    if missing:
        r.errors.append(f"declared permissions miss required: {sorted(missing)}")

    for c in skill.verification.checks:
        for ref in referenced_templates(str(c.params)):
            if ref not in defined:
                r.errors.append(f"check '{c.id}' references undefined variable '{ref}'")
        if c.kind in {"output_present", "output_type", "output_matches", "output_equals"}:
            name = c.params.get("output")
            if name not in produced:
                r.errors.append(f"check '{c.id}' targets unknown output '{name}'")
    if not skill.verification.checks:
        r.warnings.append("skill has no verification checks; results can only be 'unverified'")
    if not skill.tests:
        r.warnings.append("skill has no test scenarios")
    if skill.max_risk == Risk.HIGH:
        r.warnings.append("skill contains HIGH-risk steps: every run requires explicit approval")
    return r
