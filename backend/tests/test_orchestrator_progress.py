"""Progress persistence and event timestamps. No browser."""
from __future__ import annotations

import asyncio

from sqlalchemy import select
from test_orchestrator_routing import (
    FakeProvider,
    OkVerifier,
    _task,
    activate,
    build_skill,
    env,  # noqa: F401 - pytest fixture
)

from apppilot.db import models as m
from apppilot.execution.interfaces import ProviderStatus, StepResult
from apppilot.orchestrator.service import Orchestrator


class FinishesDuringPersist(FakeProvider):
    """Like the real provider, hands out one live object. It is still running when first polled."""

    async def wait_for_completion(self, tid, timeout_s=None):
        pt = self.tasks[tid]
        if not pt.steps:
            pt.steps = [StepResult(step_id="open", action="navigate", status="ok")]
        return pt


async def test_a_step_that_finishes_while_progress_is_being_saved_is_not_lost(env):  # noqa: F811
    sm, (ws, user) = env
    await activate(sm, ws, build_skill(with_input=False), runs=1)
    prov = FinishesDuringPersist()
    orch = Orchestrator(sm, prov, OkVerifier(None), poll_s=0.05)
    persist = orch._persist_progress

    async def persist_then_provider_finishes(task_id, ex_id, pt, seen, irreversible_ids=None):
        saved = await persist(task_id, ex_id, pt, seen, irreversible_ids)
        if len(pt.steps) == 1:  # the last step lands after the snapshot was taken, before the loop reads the status
            await asyncio.sleep(0)
            pt.steps.append(StepResult(step_id="save", action="click", status="ok"))
            pt.status = ProviderStatus.SUCCEEDED
        return saved

    orch._persist_progress = persist_then_provider_finishes
    tid = await orch.submit(ws, user, "Process the customer enquiry", application="mini-crm")
    await orch.wait(tid, 30)
    assert (await _task(sm, tid)).state == "COMPLETED"
    async with sm() as db:
        ex = (await db.execute(select(m.Execution).where(m.Execution.task_id == tid))).scalar_one()
        events = (await db.execute(select(m.ExecutionEvent).where(m.ExecutionEvent.task_id == tid, m.ExecutionEvent.type == "step"))).scalars().all()
    assert [s["step_id"] for s in ex.steps] == ["open", "save"]
    assert [e.data["step_id"] for e in events] == ["open", "save"]
    from apppilot.api.deps import iso

    assert iso(events[0].ts).endswith("+00:00")  # SQLite returns naive times; the browser must be told they are UTC
