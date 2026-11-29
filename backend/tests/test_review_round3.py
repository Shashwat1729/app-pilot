"""Regression tests for the third 2026-11-28 fix round: cancel and timeout, validation permissions, skill export, database locking."""
from __future__ import annotations

import asyncio
import io
import zipfile
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_hardening import FakeProvider, activate, build_skill, env  # noqa: F401 - env is a fixture

from apppilot.api import routes_learn
from apppilot.api.deps import Ctx
from apppilot.core.errors import Conflict, PermissionDenied
from apppilot.db import models as m
from apppilot.execution.interfaces import ProviderStatus, StepResult
from apppilot.inference.moss_router import Route
from apppilot.learning.service import LearningService
from apppilot.orchestrator.service import Orchestrator
from apppilot.skills.package import export_package, inspect_package
from apppilot.skills.service import SkillService
from apppilot.skills.spec import TestScenario
from apppilot.verification.engine import VerificationReport, VerificationStatus, Verifier

REQUEST = "Process customer enquiry for Priya Nair"


async def _state(sm, tid: str) -> str:
    async with sm() as db:
        return str((await db.execute(select(m.Task.state).where(m.Task.id == tid))).scalar_one())


async def _until(check, tries: int = 200) -> None:
    for _ in range(tries):
        if await check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def _start(sm, ws: str, orch: Orchestrator, *, irreversible: bool) -> str:
    tid = await orch.submit(ws, "usr_1", REQUEST, application="mini-crm")
    if irreversible:
        async with sm() as db:
            ap = (await db.execute(select(m.Approval).where(m.Approval.subject_id == tid))).scalar_one()
        await orch.decide_approval(ws, "usr_1", ap.id, True)
    return tid


class Ending(FakeProvider):
    """Ends every run with the given provider status."""

    def __init__(self, status: ProviderStatus) -> None:
        super().__init__()
        self.status = status

    async def wait_for_completion(self, tid, timeout_s=None):
        self.tasks[tid].status = self.status
        return self.tasks[tid]


# ---- cancel and timeout --------------------------------------------------------------------------
@pytest.mark.parametrize(("status", "irreversible", "expected"), [
    (ProviderStatus.TIMED_OUT, True, "NEEDS_INTERVENTION"),
    (ProviderStatus.CANCELLED, True, "NEEDS_INTERVENTION"),
    (ProviderStatus.TIMED_OUT, False, "TIMED_OUT"),
    (ProviderStatus.CANCELLED, False, "CANCELLED"),
])
async def test_a_stopped_run_with_an_irreversible_step_goes_to_a_person(env, status, irreversible, expected):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=irreversible))
    orch = Orchestrator(sm, Ending(status), Verifier(None), poll_s=0.05)
    tid = await _start(sm, ws, orch, irreversible=irreversible)
    await orch.wait(tid)
    assert await _state(sm, tid) == expected


async def test_a_cancel_while_the_provider_is_starting_still_stops_the_run(env):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=False))
    entered, release = asyncio.Event(), asyncio.Event()

    class SlowStart(FakeProvider):
        cancelled: list[str] = []

        async def create_task(self, req):
            entered.set()
            await release.wait()
            return await super().create_task(req)

        async def cancel_task(self, tid):
            self.cancelled.append(tid)
            return self.tasks[tid]

    prov = SlowStart()
    orch = Orchestrator(sm, prov, Verifier(None), poll_s=0.05)
    tid = await _start(sm, ws, orch, irreversible=False)
    await asyncio.wait_for(entered.wait(), 10)
    assert (await orch.cancel(ws, "usr_1", tid)).state == "CANCELLED"
    release.set()
    await orch.wait(tid, timeout=10)
    assert prov.cancelled == ["f1"]
    assert await _state(sm, tid) == "CANCELLED"


async def test_a_cancel_during_verification_is_refused(env):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=False))
    release = asyncio.Event()

    class SlowVerifier(Verifier):
        async def verify(self, *args, **kwargs):
            await release.wait()
            return await super().verify(*args, **kwargs)

    orch = Orchestrator(sm, Ending(ProviderStatus.SUCCEEDED), SlowVerifier(None), poll_s=0.05)
    tid = await _start(sm, ws, orch, irreversible=False)

    async def verifying() -> bool:
        return await _state(sm, tid) == "VERIFYING"

    await _until(verifying)
    with pytest.raises(Conflict, match="verified"):
        await orch.cancel(ws, "usr_1", tid)
    release.set()
    await orch.wait(tid, timeout=10)


# ---- validation needs the application's grant ----------------------------------------------------
async def test_validation_refuses_a_skill_the_application_does_not_grant(env):  # noqa: F811
    sm, (ws, _) = env
    async with sm() as db:
        app = (await db.execute(select(m.Application).where(m.Application.workspace_id == ws))).scalar_one()
        app.granted_permissions = ["browser_read"]
        _, v = await SkillService(db, ws, "usr_1").create_draft(build_skill(irreversible=False))
        await db.commit()
        prov = FakeProvider()
        with pytest.raises(PermissionDenied, match="browser_write"):
            await LearningService(db, ws, "usr_1", prov, Verifier(None)).validate(v.id, extra_inputs=[{"customer_name": "A B"}])
    assert not prov.requests


# ---- export --------------------------------------------------------------------------------------
def _named_skill(*, in_target: bool):
    sk = build_skill(irreversible=False)
    sk.description = "Reply to Priya Nair about their enquiry"
    sk.intent_phrases = ["process enquiry from priya nair"]
    sk.execution.steps[1].note = "Open enquiry from Priya Nair"
    sk.inputs[0].description = "Customer, for example Priya Nair"
    sk.inputs[0].aliases = ["Priya Nair"]
    sk.tests = [TestScenario(id="demonstration_replay", inputs={"customer_name": "Priya Nair"}, origin="demonstration")]
    if in_target:
        sk.execution.steps[1].target.name = "Open Priya Nair"  # type: ignore[union-attr]
    return sk


def _unzipped(data: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n).decode() for n in z.namelist()}


def test_export_removes_demonstration_values_from_descriptive_text():
    files = _unzipped(export_package(_named_skill(in_target=False)))
    assert not [n for n, text in files.items() if "priya" in text.lower()]
    skill, insp = inspect_package(export_package(_named_skill(in_target=False)))
    assert skill.description == "Reply to <customer_name> about their enquiry" and insp.integrity_ok


def test_export_names_the_run_fields_that_still_hold_a_demonstration_value():
    files = _unzipped(export_package(_named_skill(in_target=True)))
    meta = next(text for n, text in files.items() if n.endswith("metadata.json"))
    assert "execution.steps[1].target.name" in meta and "priya" not in meta.lower()


# ---- no SQLite write lock across slow work -------------------------------------------------------
async def _another_writer(sm, ws: str) -> None:
    """Fails if someone else holds SQLite's write lock for longer than three seconds."""
    async with sm() as db:
        db.add(m.UsageRecord(workspace_id=ws, task_id=None, provider="other", kind="execution", units={}, cost_usd=None))
        await asyncio.wait_for(db.commit(), 3)


class HeldRouter:
    def __init__(self, error: Exception | None = None) -> None:
        self.entered, self.release, self.error = asyncio.Event(), asyncio.Event(), error

    async def route(self, request, skills, *, today=None):
        self.entered.set()
        await asyncio.wait_for(self.release.wait(), 20)
        if self.error:
            raise self.error
        return Route("process-enquiry", model="m", input_tokens=1, output_tokens=1, cost_usd=0.001)


async def _tasks(sm) -> list[m.Task]:
    async with sm() as db:
        return list((await db.execute(select(m.Task))).scalars())


@pytest.mark.parametrize("via_input", [False, True])
async def test_the_database_is_writable_while_the_router_is_being_called(env, via_input):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=False))
    router = HeldRouter()
    orch = Orchestrator(sm, Ending(ProviderStatus.CANCELLED), Verifier(None), poll_s=0.05, router=router)
    if via_input:
        waiting = Orchestrator(sm, FakeProvider(), Verifier(None))
        tid = await waiting.submit(ws, "usr_1", "process customer enquiry", application="mini-crm")
        assert await _state(sm, tid) == "WAITING_FOR_INPUT"
        pending = asyncio.create_task(orch.provide_input(ws, "usr_1", tid, {"customer_name": "A B"}))
    else:
        pending = asyncio.create_task(orch.submit(ws, "usr_1", REQUEST, application="mini-crm"))
    await asyncio.wait_for(router.entered.wait(), 10)
    await _another_writer(sm, ws)
    router.release.set()
    await pending
    await orch.shutdown()


async def test_a_cancel_during_planning_is_kept_and_nothing_runs(env):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=False))
    router, prov = HeldRouter(), FakeProvider()
    orch = Orchestrator(sm, prov, Verifier(None), router=router)
    pending = asyncio.create_task(orch.submit(ws, "usr_1", REQUEST, application="mini-crm"))
    await asyncio.wait_for(router.entered.wait(), 10)
    await orch.cancel(ws, "usr_1", (await _tasks(sm))[0].id)
    router.release.set()
    tid = await pending
    assert await _state(sm, tid) == "CANCELLED" and not prov.requests
    async with sm() as db:  # the call was made and billed, so its estimate is still recorded
        assert (await db.execute(select(m.UsageRecord).where(m.UsageRecord.kind == "routing"))).scalars().all()


async def test_a_crash_during_planning_does_not_leave_the_task_in_planning(env):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=False))
    router = HeldRouter(error=RuntimeError("boom"))
    router.release.set()
    orch = Orchestrator(sm, FakeProvider(), Verifier(None), router=router)
    with pytest.raises(RuntimeError):
        await orch.submit(ws, "usr_1", REQUEST, application="mini-crm")
    assert [t.state for t in await _tasks(sm)] == ["FAILED"]


async def test_restart_fails_a_task_left_in_planning(env):  # noqa: F811
    sm, (ws, _) = env
    async with sm() as db:
        db.add(m.Task(workspace_id=ws, user_id="u", request="x", state="PLANNING", inputs={}, budget={}))
        await db.commit()
    assert await Orchestrator(sm, FakeProvider(), Verifier(None)).recover() == 1
    assert [t.state for t in await _tasks(sm)] == ["FAILED"]


async def test_validation_does_not_lock_the_database_between_scenarios(env):  # noqa: F811
    sm, (ws, _) = env

    class WritesElsewhere(FakeProvider):
        async def create_task(self, req):
            await _another_writer(sm, ws)
            return await super().create_task(req)

        async def wait_for_completion(self, tid, timeout_s=None):
            return self.tasks[tid].model_copy(update={"status": ProviderStatus.SUCCEEDED, "final_url": "http://127.0.0.1:9/",
                                                      "steps": [StepResult(step_id="open", action="navigate", status="ok")]})

    class Priced(Verifier):
        async def verify(self, skill, task, inputs, **kw):
            return VerificationReport(agent_reported_success=True, provider_status="SUCCEEDED", status=VerificationStatus.VERIFIED, confidence=1.0,
                                      model_calls=[{"provider": "moss", "model": "m", "input_tokens": 1, "output_tokens": 1, "cost_usd": 0.001}])

    async with sm() as db:
        _, v = await SkillService(db, ws, "usr_1").create_draft(build_skill(irreversible=False))
        await db.commit()
        ls = LearningService(db, ws, "usr_1", WritesElsewhere(), Priced(None), moss_budget_usd=1.0)
        # three runs: the first run's spend row only reaches the database during the second, so the third is the one that was blocked
        rep = await ls.validate(v.id, extra_inputs=[{"customer_name": "A B"}, {"customer_name": "C D"}, {"customer_name": "E F"}])
        await db.commit()
        assert len(rep.results) == 3
        saved = (await db.execute(select(m.UsageRecord).where(m.UsageRecord.kind == "verification"))).scalars().all()
        assert len(saved) == len(rep.results)


def _fake_recording(monkeypatch, on_start):
    closed: list[bool] = []

    class Session:
        async def restrict_hosts(self, hosts): ...
        async def close(self):
            closed.append(True)

    class Runtime:
        async def new_session(self, headless=None):
            return Session()

    class Recorder:
        def __init__(self, *a, **k) -> None: ...
        async def start(self, url):
            await on_start()

    state = SimpleNamespace(limiter=SimpleNamespace(check=lambda key: None), runtime=Runtime(), recordings={})
    monkeypatch.setattr(routes_learn, "svc", lambda request: state)
    monkeypatch.setattr(routes_learn, "DemonstrationRecorder", Recorder)
    return state, closed


async def test_starting_a_recording_does_not_lock_the_database(env, monkeypatch):  # noqa: F811
    sm, (ws, _) = env
    state, closed = _fake_recording(monkeypatch, lambda: _another_writer(sm, ws))
    async with sm() as db:
        body = routes_learn.StartDemoIn(application="mini-crm", intent="try it")
        out = await routes_learn.start_demo(body, request=None, ctx=Ctx(ws=ws, user="u", role="admin"), db=db)  # type: ignore[arg-type]
    assert out["status"] == "RECORDING" and out["id"] in state.recordings
    assert not closed


async def test_a_failed_start_does_not_leave_a_browser_running(env, monkeypatch):  # noqa: F811
    sm, (ws, _) = env

    async def started() -> None: ...

    async def broken_audit(*args, **kwargs):
        raise RuntimeError("database is locked")

    state, closed = _fake_recording(monkeypatch, started)
    monkeypatch.setattr(routes_learn, "audit", broken_audit)
    async with sm() as db:
        body = routes_learn.StartDemoIn(application="mini-crm", intent="try it")
        with pytest.raises(RuntimeError):
            await routes_learn.start_demo(body, request=None, ctx=Ctx(ws=ws, user="u", role="admin"), db=db)  # type: ignore[arg-type]
    assert closed == [True] and not state.recordings


async def test_retrieval_runs_only_for_a_chosen_skill_and_without_a_write_lock(env):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=False))
    queries: list[str] = []

    class Memory:
        name = "fake"

        async def search(self, text, limit):
            await _another_writer(sm, ws)
            queries.append(text)  # only reached if the write got through (external_notes swallows provider errors)
            return [SimpleNamespace(text="refunds go through the billing queue", score=0.9)]

    orch = Orchestrator(sm, Ending(ProviderStatus.CANCELLED), Verifier(None), poll_s=0.05, external_memory=Memory())
    await orch.submit(ws, "usr_1", "water the office plants", application="mini-crm")
    assert not queries  # no skill matched, so nothing is sent to retrieval
    tid = await orch.submit(ws, "usr_1", REQUEST, application="mini-crm")
    assert len(queries) == 1
    plan = next(t.plan for t in await _tasks(sm) if t.id == tid)
    assert plan["selected"] and plan["input_sources"] and any("billing queue" in n["content"] for n in plan["memory"])
    await orch.shutdown()
