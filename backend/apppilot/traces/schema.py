"""Shared trace format for all learning sources (browser demo, guided demo, agent execution).

Observation, action, result and interpretation are kept in separate fields. Only observations
and results are *evidence*; `interpretation` is annotation and is never used to justify steps.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from apppilot.core.util import canonical_json, sha256_hex, utcnow
from apppilot.skills.spec import Action, Target

TraceSource = Literal["browser_demo", "guided", "execution"]


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str | None = None
    title: str | None = None
    text_excerpt: str | None = None  # visible text, truncated
    aria: str | None = None  # accessibility snapshot (YAML text) when captured
    screenshot_ref: str | None = None  # artifact reference
    state: dict[str, Any] = Field(default_factory=dict)


class ActionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Action
    target: Target | None = None
    dom_selector: str | None = None
    accessible_name: str | None = None
    element_tag: str | None = None
    element_text: str | None = None  # visible text of the element at action time
    value: str | None = None  # redacted when sensitive
    value_redacted: bool = False
    input_type: str | None = None
    options: list[str] | None = None  # select options observed at action time
    output_name: str | None = None  # for extract actions: user/derived name of the captured value


class ActionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    success: bool = True
    error: str | None = None
    duration_ms: int | None = None
    # an issued action is not proof of success: `confirmed` is True only if the after-state
    # was observed to differ/match expectations.
    confirmed: bool | None = None


class TraceEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    seq: int
    ts: datetime = Field(default_factory=utcnow)
    before: Observation | None = None
    action: ActionRecord | None = None
    after: Observation | None = None
    result: ActionResult | None = None
    user_intervention: bool = False
    interpretation: str | None = None  # human/LLM annotation — NOT evidence
    note: str | None = None  # guided-demonstration free text


class Trace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    source: TraceSource
    application: str | None = None
    intent: str = ""
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None
    events: list[TraceEvent] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def content_hash(self) -> str:
        payload = [e.model_dump(mode="json", exclude={"ts", "interpretation"}) for e in self.events]
        return sha256_hex(canonical_json(payload))

    def event(self, event_id: str) -> TraceEvent | None:
        return next((e for e in self.events if e.id == event_id), None)
