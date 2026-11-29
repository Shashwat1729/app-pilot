"""Provider-independent execution interfaces. Optional capabilities are explicit flags."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from apppilot.skills.spec import Skill
from apppilot.traces.schema import Trace


class ProviderStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"  # provider-reported; NOT proof of task success
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    NEEDS_APPROVAL = "NEEDS_APPROVAL"


TERMINAL = {ProviderStatus.SUCCEEDED, ProviderStatus.FAILED, ProviderStatus.CANCELLED, ProviderStatus.TIMED_OUT, ProviderStatus.NEEDS_APPROVAL}


class ProviderCapabilities(BaseModel):
    supports_cancel: bool = True
    supports_trace: bool = True
    supports_artifacts: bool = True
    supports_resume: bool = False
    supports_skill_runs: bool = True
    supports_goal_tasks: bool = False
    reports_cost: bool = False
    is_mock: bool = False


class Cost(BaseModel):
    """Only populated when a provider actually reports it. Never estimated silently."""

    amount: float | None = None
    currency: str = "USD"
    units: dict[str, float] = Field(default_factory=dict)  # e.g. tokens, credits
    source: str = "provider"


class TaskRequest(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    kind: str = "skill_run"  # skill_run | goal
    skill: Skill | None = None
    goal: str | None = None
    output_schema: dict[str, Any] | None = None  # goal tasks: JSON Schema (type object) the provider's answer must match
    inputs: dict[str, Any] = Field(default_factory=dict)
    base_url: str = ""  # application origin (prepended to relative navigate targets)
    allowed_hosts: list[str] = Field(default_factory=list)
    approved_step_ids: list[str] = Field(default_factory=list)
    timeout_s: int = 180
    max_steps: int = 200
    idempotency_key: str | None = None
    headless: bool | None = None
    capture_screenshots: bool = False
    resume_from_step: str | None = None  # only honoured when provider supports_resume
    storage_state: dict[str, Any] | None = None  # user-controlled session
    # Optional synchronous progress hook (awaited BEFORE the step proceeds). The orchestrator uses it to
    # persist "irreversible step started" exactly; providers that cannot call it are treated conservatively.
    on_step_event: Callable[[str, dict[str, Any]], Awaitable[None]] | None = Field(default=None, exclude=True)


class StepResult(BaseModel):
    step_id: str
    action: str
    status: str  # ok | failed | skipped | blocked
    attempts: int = 1
    started_at: datetime | None = None
    duration_ms: int | None = None
    error: str | None = None
    error_code: str | None = None
    output: Any | None = None
    url: str | None = None
    screenshot: str | None = None
    irreversible: bool = False


class ProviderTask(BaseModel):
    id: str
    provider: str
    status: ProviderStatus = ProviderStatus.QUEUED
    outputs: dict[str, Any] = Field(default_factory=dict)
    steps: list[StepResult] = Field(default_factory=list)
    error: str | None = None
    error_code: str | None = None
    cost: Cost | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    final_url: str | None = None
    is_mock: bool = False
    last_started_step: str | None = None  # in-flight marker for recovery decisions


@runtime_checkable
class ExecutionProvider(Protocol):
    name: str
    capabilities: ProviderCapabilities

    async def create_task(self, request: TaskRequest) -> ProviderTask: ...
    async def get_task(self, task_id: str) -> ProviderTask: ...
    async def wait_for_completion(self, task_id: str, timeout_s: float | None = None) -> ProviderTask: ...
    async def cancel_task(self, task_id: str) -> ProviderTask: ...
    async def get_trace(self, task_id: str) -> Trace | None: ...
    async def get_artifacts(self, task_id: str) -> list[str]: ...
