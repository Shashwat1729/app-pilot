"""Local Playwright execution provider: runs skill steps deterministically in an isolated context."""
from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from pathlib import Path

from apppilot.core.errors import NotFound, ValidationFailed
from apppilot.core.logging import get_logger
from apppilot.core.util import new_id
from apppilot.execution.interfaces import (
    TERMINAL,
    ProviderCapabilities,
    ProviderStatus,
    ProviderTask,
    TaskRequest,
)
from apppilot.execution.runner import Cancelled, RunFailure, SkillRunner
from apppilot.observation.browser import BrowserRuntime, BrowserSession
from apppilot.traces.schema import Trace

log = get_logger("playwright_provider")


class _Live:
    def __init__(self) -> None:
        self.task: ProviderTask
        self.trace: Trace | None = None
        self.cancel = asyncio.Event()
        self.done = asyncio.Event()
        self.bg: asyncio.Task[None] | None = None
        self.session: BrowserSession | None = None
        self.shots: list[str] = []


class PlaywrightProvider:
    name = "playwright"
    capabilities = ProviderCapabilities(
        supports_cancel=True, supports_trace=True, supports_artifacts=True, supports_resume=True,
        supports_skill_runs=True, supports_goal_tasks=False, reports_cost=False,
    )

    def __init__(self, runtime: BrowserRuntime, artifacts_dir: Path) -> None:
        self.rt = runtime
        self.artifacts_dir = artifacts_dir
        self._tasks: dict[str, _Live] = {}
        self._idem: dict[str, str] = {}

    async def create_task(self, request: TaskRequest) -> ProviderTask:
        if request.kind != "skill_run" or request.skill is None:
            raise ValidationFailed("PlaywrightProvider only runs skill_run tasks (no goal-driven mode)")
        if request.idempotency_key and request.idempotency_key in self._idem:
            return self._tasks[self._idem[request.idempotency_key]].task  # duplicate request → same task
        tid = new_id("pw_")
        live = _Live()
        live.task = ProviderTask(id=tid, provider=self.name, status=ProviderStatus.QUEUED)
        self._tasks[tid] = live
        if request.idempotency_key:
            self._idem[request.idempotency_key] = tid
        live.bg = asyncio.create_task(self._run(tid, live, request), name=f"pw-{tid}")
        return live.task

    async def _run(self, tid: str, live: _Live, req: TaskRequest) -> None:
        task = live.task
        task.started_at = datetime.now(UTC)
        task.status = ProviderStatus.RUNNING
        session: BrowserSession | None = None
        try:
            session = await self.rt.new_session(headless=req.headless)
            live.session = session
            await session.restrict_hosts(req.allowed_hosts)
            shots = self.artifacts_dir / "runs" / tid if req.capture_screenshots else None
            assert req.skill is not None

            runner_ref: list[SkillRunner] = []

            async def sink(kind: str, data: dict[str, object]) -> None:
                if kind == "step_started":
                    task.last_started_step = str(data["step_id"])
                if runner_ref:
                    task.steps = list(runner_ref[0].results)  # live progress, not only at the end
                if req.on_step_event is not None:
                    await req.on_step_event(kind, dict(data))

            runner = SkillRunner(
                session, req.skill, req.inputs, base_url=req.base_url, allowed_hosts=req.allowed_hosts,
                approved_step_ids=set(req.approved_step_ids), cancel_event=live.cancel, sink=sink,
                shots_dir=shots, capture_all=req.capture_screenshots, max_steps=req.max_steps,
                skip_until=req.resume_from_step,
            )
            runner_ref.append(runner)
            live.trace = runner.trace
            try:
                outputs = await asyncio.wait_for(runner.run(), timeout=req.timeout_s)
                task.outputs = {k: v for k, v in outputs.items()}
                task.status = ProviderStatus.SUCCEEDED
            finally:
                task.steps = runner.results
                task.final_url = await session.url() if runner.results else None
                if shots and shots.exists():
                    live.shots = sorted(str(p) for p in shots.glob("*.png"))
        except TimeoutError:
            task.status, task.error, task.error_code = ProviderStatus.TIMED_OUT, "task timed out", "timeout"
        except Cancelled:
            task.status = ProviderStatus.CANCELLED
        except RunFailure as e:
            task.status = ProviderStatus.NEEDS_APPROVAL if e.code == "approval_required" else ProviderStatus.FAILED
            task.error, task.error_code = str(e), e.code
        except asyncio.CancelledError:
            task.status = ProviderStatus.CANCELLED
            raise
        except Exception as e:  # noqa: BLE001 - provider boundary: any failure becomes a FAILED task with error
            log.error("task_crashed", task=tid, error=str(e))
            task.status, task.error, task.error_code = ProviderStatus.FAILED, str(e), getattr(e, "code", "tool_failure")
        finally:
            task.ended_at = datetime.now(UTC)
            if session:
                await session.close()
            live.done.set()

    async def get_task(self, task_id: str) -> ProviderTask:
        live = self._tasks.get(task_id)
        if not live:
            raise NotFound(f"task {task_id} not found")
        return live.task

    async def wait_for_completion(self, task_id: str, timeout_s: float | None = None) -> ProviderTask:
        live = self._tasks.get(task_id)
        if not live:
            raise NotFound(f"task {task_id} not found")
        if live.task.status not in TERMINAL:
            await asyncio.wait_for(live.done.wait(), timeout_s)
        return live.task

    async def cancel_task(self, task_id: str) -> ProviderTask:
        live = self._tasks.get(task_id)
        if not live:
            raise NotFound(f"task {task_id} not found")
        live.cancel.set()
        if live.bg and not live.bg.done():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(live.done.wait(), 10)
        return live.task

    async def get_trace(self, task_id: str) -> Trace | None:
        live = self._tasks.get(task_id)
        return live.trace if live else None

    async def get_artifacts(self, task_id: str) -> list[str]:
        live = self._tasks.get(task_id)
        return list(live.shots) if live else []
