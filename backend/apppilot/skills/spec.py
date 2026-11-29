"""Skill Specification v1.0 — structured, versioned, testable artifact (not a prompt).

Execution is performed by a deterministic interpreter over a *closed* action vocabulary.
Free text in a skill (description, instructions) is never executed or treated as authority.
"""
from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "1.0"
APP_VERSION = "0.1.0"  # the platform version a skill's `compatibility.apppilot` range is checked against
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{1,62}$")
TEMPLATE_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SkillStatus(StrEnum):
    DRAFT = "DRAFT"
    VALIDATING = "VALIDATING"
    TESTED = "TESTED"
    APPROVED = "APPROVED"
    ACTIVE = "ACTIVE"
    DEPRECATED = "DEPRECATED"
    REJECTED = "REJECTED"
    DISABLED = "DISABLED"


class Risk(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"

    @property
    def rank(self) -> int:
        return {"LOW": 0, "MEDIUM": 1, "HIGH": 2}[self.value]


class Action(StrEnum):
    """Closed action vocabulary. Anything else is rejected at validation time."""

    NAVIGATE = "navigate"
    INSPECT_PAGE = "inspect_page"
    CLICK = "click"
    FILL = "fill"
    SELECT = "select"
    PRESS = "press"
    WAIT_FOR = "wait_for"
    EXTRACT_TEXT = "extract_text"
    EXTRACT_TABLE = "extract_table"
    ASSERT_TEXT = "assert_text"
    ASSERT_URL = "assert_url"


# Actions that only read; everything else mutates page/app state.
READ_ONLY_ACTIONS = {
    Action.NAVIGATE, Action.INSPECT_PAGE, Action.WAIT_FOR, Action.EXTRACT_TEXT,
    Action.EXTRACT_TABLE, Action.ASSERT_TEXT, Action.ASSERT_URL,
}

PERMISSIONS = {"browser_read", "browser_write", "browser_submit", "network_read"}


class Target(Strict):
    """Locator candidates in priority order: test_id → role+name → label/text → css."""

    test_id: str | None = None
    role: str | None = None
    name: str | None = None
    label: str | None = None
    text: str | None = None
    css: str | None = None

    @model_validator(mode="after")
    def _need_one(self) -> Target:
        if not any([self.test_id, self.role, self.label, self.text, self.css]):
            raise ValueError("target needs at least one locator")
        return self

    def describe(self) -> str:
        parts = [f"{k}={v!r}" for k, v in self.model_dump(exclude_none=True).items()]
        return ", ".join(parts)


class InputSpec(Strict):
    name: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")
    type: Literal["string", "integer", "number", "boolean", "date", "enum"] = "string"
    required: bool = True
    description: str = ""
    default: Any | None = None
    enum: list[str] | None = None
    pattern: str | None = None
    aliases: list[str] = Field(default_factory=list)  # phrases used to find this value in NL requests
    sensitive: bool = False
    derived_from_demo: str | None = None  # the literal value seen in the demonstration (evidence)

    @model_validator(mode="after")
    def _enum_ok(self) -> InputSpec:
        if self.type == "enum" and not self.enum:
            raise ValueError("enum input requires enum values")
        if self.pattern:
            re.compile(self.pattern)
        return self


class Step(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,40}$")
    action: Action
    target: Target | None = None
    value: str | None = None  # template; supports {{input}} and {{output_of_prior_step}}
    output: str | None = None  # name stored in run context; exposed if listed in expected_outputs
    risk: Risk = Risk.LOW
    irreversible: bool = False
    optional: bool = False
    timeout_ms: int | None = Field(default=None, ge=100, le=120_000)
    postcondition: Check | None = None
    evidence: list[str] = Field(default_factory=list)  # trace event ids supporting this step
    note: str = ""

    @model_validator(mode="after")
    def _shape(self) -> Step:
        a = self.action
        needs_target = {Action.CLICK, Action.FILL, Action.SELECT, Action.EXTRACT_TEXT,
                        Action.EXTRACT_TABLE}
        if a in needs_target and self.target is None:
            raise ValueError(f"action {a.value} requires a target")
        needs_value = {Action.NAVIGATE, Action.FILL, Action.SELECT, Action.PRESS,
                       Action.ASSERT_TEXT, Action.ASSERT_URL}
        if a in needs_value and self.value is None:
            raise ValueError(f"action {a.value} requires a value")
        if a in {Action.EXTRACT_TEXT, Action.EXTRACT_TABLE} and not self.output:
            raise ValueError(f"action {a.value} requires an output name")
        return self


class Check(Strict):
    """A verification condition. Evaluated by the independent verification engine."""

    id: str = Field(default="check", pattern=r"^[a-z][a-z0-9_]{0,40}$")
    kind: Literal[
        "output_present", "output_type", "output_matches", "output_equals",
        "url_matches", "element_exists", "element_text", "text_contains", "probe_equals", "semantic",
    ]
    params: dict[str, Any] = Field(default_factory=dict)
    mandatory: bool = True
    description: str = ""


class OutputSpec(Strict):
    name: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")
    type: Literal["string", "integer", "number", "boolean", "array", "object"] = "string"
    required: bool = True
    description: str = ""


class Verification(Strict):
    mode: Literal["all", "any"] = "all"
    checks: list[Check] = Field(default_factory=list)


class Recovery(Strict):
    max_step_retries: int = Field(default=1, ge=0, le=5)
    reobserve_on_failure: bool = True
    # Deliberately no free-form "fix it" strategy: failed runs are reported, not self-modified.


class TestScenario(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_\-]{0,40}$")
    description: str = ""
    inputs: dict[str, Any]
    expected_outputs: dict[str, Any] = Field(default_factory=dict)  # exact values when known
    expect_failure: bool = False
    origin: Literal["demonstration", "generated", "user", "regression"] = "generated"


class Provenance(Strict):
    source: Literal["demonstration", "guided", "execution", "manual", "import", "revision"] = "manual"
    demonstration_id: str | None = None
    trace_hash: str | None = None
    parent_version: str | None = None
    imported_from: str | None = None
    evidence_coverage: float | None = None  # fraction of steps backed by trace events
    notes: str = ""


class Dependency(Strict):
    skill_id: str
    version_range: str = "*"


class Compatibility(Strict):
    apppilot: str = ">=0.1"
    schema_version: str = SCHEMA_VERSION
    providers: list[str] = Field(default_factory=lambda: ["playwright"])


class Execution(Strict):
    strategy: Literal["deterministic", "adaptive"] = "deterministic"
    steps: list[Step]


class AppRef(Strict):
    id: str  # application slug, e.g. "mini-crm"
    base_url_hint: str | None = None


class Skill(Strict):
    id: str
    name: str = Field(min_length=2, max_length=120)
    description: str = ""
    version: str = "1.0.0"
    category: str = "browser"
    author: str = "unknown"
    license: str = "MIT"
    created_at: datetime | None = None
    updated_at: datetime | None = None
    intent_phrases: list[str] = Field(default_factory=list)  # retrieval aids, never executed
    applications: list[AppRef] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=lambda: ["browser"])
    inputs: list[InputSpec] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=lambda: ["browser_available"])
    permissions: list[str] = Field(default_factory=list)
    execution: Execution
    expected_outputs: list[OutputSpec] = Field(default_factory=list)
    verification: Verification = Field(default_factory=Verification)
    recovery: Recovery = Field(default_factory=Recovery)
    tests: list[TestScenario] = Field(default_factory=list)
    provenance: Provenance = Field(default_factory=Provenance)
    dependencies: list[Dependency] = Field(default_factory=list)
    compatibility: Compatibility = Field(default_factory=Compatibility)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not SLUG_RE.match(v):
            raise ValueError("skill id must be a lowercase slug")
        return v

    @field_validator("version")
    @classmethod
    def _ver(cls, v: str) -> str:
        if not SEMVER_RE.match(v):
            raise ValueError("version must be MAJOR.MINOR.PATCH")
        return v

    @property
    def max_risk(self) -> Risk:
        r = Risk.LOW
        for s in self.execution.steps:
            if s.risk.rank > r.rank:
                r = s.risk
        return r


class SkillDocument(Strict):
    """On-disk / wire envelope: `schema_version` + `skill`."""

    schema_version: str = SCHEMA_VERSION
    skill: Skill


Step.model_rebuild()


def referenced_templates(text: str | None) -> set[str]:
    return set(TEMPLATE_RE.findall(text)) if text else set()


def render_template(text: str, ctx: dict[str, Any]) -> str:
    def sub(m: re.Match[str]) -> str:
        k = m.group(1)
        if k not in ctx:
            raise KeyError(k)
        return str(ctx[k])

    return TEMPLATE_RE.sub(sub, text)


def render_target(t: Target, ctx: dict[str, Any]) -> Target:
    data = {k: (render_template(v, ctx) if isinstance(v, str) else v)
            for k, v in t.model_dump(exclude_none=True).items()}
    return Target(**data)


def bump_version(version: str, part: Literal["major", "minor", "patch"]) -> str:
    a, b, c = (int(x) for x in version.split("."))
    if part == "major":
        return f"{a + 1}.0.0"
    if part == "minor":
        return f"{a}.{b + 1}.0"
    return f"{a}.{b}.{c + 1}"


def version_tuple(v: str) -> tuple[int, int, int]:
    a, b, c = (int(x) for x in v.split("."))
    return a, b, c
