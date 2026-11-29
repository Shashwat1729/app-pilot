"""Scripted mock provider for tests and offline UI development.

Everything it produces is flagged `is_mock=True`; reports and the UI surface that flag. It is never
registered as a default provider and never claims verified success on its own.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from apppilot.core.errors import NotFound
from apppilot.core.util import new_id
from apppilot.execution.interfaces import (
    TERMINAL,
    ProviderCapabilities,
    ProviderStatus,
    ProviderTask,
    StepResult,
    TaskRequest,
)
from apppilot.traces.schema import Trace


class MockProvider:
    name = "mock"
    capabilities = ProviderCapabilities(supports_resume=False, is_mock=True)

    def __init__(self, *, outputs: dict[str, Any] | None = None, fail_at: str | None = None,
                 delay_s: float = 0.0, status: ProviderStatus = ProviderStatus.SUCCEEDED,
                 error_code: str = "tool_failure") -> None:
        self.outputs, self.fail_at, self.delay_s = outputs or {}, fail_at, delay_s
        self.final_status, self.error_code = status, error_code
        self._tasks: dict[str, ProviderTask] = {}
        self._done: dict[str, asyncio.Event] = {}
        self._cancel: dict[str, asyncio.Event] = {}
        self.calls = 0

    async def create_task(self, request: TaskRequest) -> ProviderTask:
        self.calls += 1
        tid = new_id("mock_")
        t = ProviderTask(id=tid, provider=self.name, status=ProviderStatus.RUNNING, is_mock=True,
                         started_at=datetime.now(UTC))
        self._tasks[tid], self._done[tid], self._cancel[tid] = t, asyncio.Event(), asyncio.Event()
        asyncio.create_task(self._run(t, request))
        return t

    async def _run(self, t: ProviderTask, req: TaskRequest) -> None:
        try:
            for s in (req.skill.execution.steps if req.skill else []):
                if self._cancel[t.id].is_set():
                    t.status = ProviderStatus.CANCELLED
                    return
                if self.delay_s:
                    await asyncio.sleep(self.delay_s)
                t.last_started_step = s.id
                if s.id == self.fail_at:
                    t.steps.append(StepResult(step_id=s.id, action=s.action.value, status="failed", error="mock failure",
                                              error_code=self.error_code))
                    t.status, t.error, t.error_code = ProviderStatus.FAILED, "mock failure", self.error_code
                    return
                t.steps.append(StepResult(step_id=s.id, action=s.action.value, status="ok"))
            t.outputs = dict(self.outputs)
            t.status = self.final_status
        finally:
            t.ended_at = datetime.now(UTC)
            self._done[t.id].set()

    async def get_task(self, task_id: str) -> ProviderTask:
        if task_id not in self._tasks:
            raise NotFound(task_id)
        return self._tasks[task_id]

    async def wait_for_completion(self, task_id: str, timeout_s: float | None = None) -> ProviderTask:
        t = await self.get_task(task_id)
        if t.status not in TERMINAL:
            await asyncio.wait_for(self._done[task_id].wait(), timeout_s)
        return t

    async def cancel_task(self, task_id: str) -> ProviderTask:
        self._cancel[task_id].set()
        await asyncio.wait_for(self._done[task_id].wait(), 5)
        return self._tasks[task_id]

    async def get_trace(self, task_id: str) -> Trace | None:
        return None

    async def get_artifacts(self, task_id: str) -> list[str]:
        return []
