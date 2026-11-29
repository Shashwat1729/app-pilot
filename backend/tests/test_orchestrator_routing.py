"""Fast (no-browser) orchestrator tests for the optional Moss skill router and honest failure handling.

These pin the safety-critical routing seams that used to live only in the real-Chromium e2e module:
* a Moss decline (no tool / several tools / unknown tool) fails honestly and runs nothing;
* a Moss failure falls back to local matching and the run proceeds;
* a re-plan after the user supplied an input keeps the earlier Moss-chosen skill.
No Playwright, no demo server: FakeProvider + SQLite only.
"""
from __future__ import annotations

import pytest_asyncio
from sqlalchemy import select

from apppilot.core.errors import ProviderUnavailable
from apppilot.db import models as m
from apppilot.db.session import create_all, make_engine, make_sessionmaker
from apppilot.execution.interfaces import (
    ProviderCapabilities,
    ProviderStatus,
    ProviderTask,
    StepResult,
)
from apppilot.inference.moss_router import Route
from apppilot.orchestrator.service import Orchestrator
from apppilot.skills.service import SkillService
from apppilot.skills.spec import Action, AppRef, Execution, InputSpec, Skill, Step, Target
from apppilot.verification.engine import VerificationReport, VerificationStatus, Verifier


def build_skill(*, irreversible: bool = False, with_input: bool = True) -> Skill:
    steps = [Step(id="open", action=Action.NAVIGATE, value="/demo/crm/enquiries", evidence=["e1"], risk="LOW"),
             Step(id="save", action=Action.CLICK, target=Target(role="button", name="Save changes"), evidence=["e2"], risk="MEDIUM")]
    return Skill(id="process-enquiry", name="Process customer enquiry", description="Update an enquiry in the CRM",
                 applications=[AppRef(id="mini-crm")],
                 inputs=[InputSpec(name="customer_name", derived_from_demo="Priya Nair")] if with_input else [],
                 intent_phrases=["process customer enquiry"], execution=Execution(steps=steps),
                 permissions=["browser_read", "browser_write"], provenance={"source": "demonstration"})


class FakeProvider:
    name = "fake"
    capabilities = ProviderCapabilities(is_mock=False)

    def __init__(self) -> None:
        self.requests: list = []
        self.tasks: dict[str, ProviderTask] = {}

    async def create_task(self, req):
        self.requests.append(req)
        pt = ProviderTask(id=f"f{len(self.requests)}", provider="fake", status=ProviderStatus.RUNNING)
        self.tasks[pt.id] = pt
        if req.on_step_event:
            await req.on_step_event("step_started", {"step_id": "open"})
        pt.last_started_step = "open"
        return pt

    async def get_task(self, tid): return self.tasks[tid]
    async def wait_for_completion(self, tid, timeout_s=None):
        raise TimeoutError
    async def cancel_task(self, tid): return self.tasks[tid]
    async def get_trace(self, tid): return None
    async def get_artifacts(self, tid): return []


class OkProvider(FakeProvider):
    async def wait_for_completion(self, tid, timeout_s=None):
        return self.tasks[tid].model_copy(update={"status": ProviderStatus.SUCCEEDED, "steps": [StepResult(step_id="open", action="navigate", status="ok")],
                                                        "final_url": "http://127.0.0.1:9/"})


class OkVerifier(Verifier):
    async def verify(self, skill, task, inputs, **kw):
        return VerificationReport(agent_reported_success=True, provider_status="SUCCEEDED", status=VerificationStatus.VERIFIED, confidence=1.0)


class _FakeRouter:
    def __init__(self, result):
        self.result, self.calls = result, 0

    async def route(self, request, skills, *, today=None):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest_asyncio.fixture
async def env(tmp_path):
    eng = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'r.sqlite').as_posix()}")
    await create_all(eng)
    sm = make_sessionmaker(eng)
    async with sm() as db:
        ws = m.Workspace(name="w"); db.add(ws); await db.flush()
        db.add(m.Application(workspace_id=ws.id, slug="mini-crm", name="Mini CRM", base_url="http://127.0.0.1:9", allowed_domains=["127.0.0.1"],
                             granted_permissions=["browser_read", "browser_write"], is_demo=False))
        await db.commit()
        ids = (ws.id, "usr_1")
    yield sm, ids
    await eng.dispose()


async def activate(sm, ws, skill: Skill, runs: int = 0) -> str:
    async with sm() as db:
        svc = SkillService(db, ws, "usr_1")
        _, v = await svc.create_draft(skill)
        await svc.record_validation(v.id, passed=True, report={})
        await svc.approve_and_activate(v.id)
        if runs:
            for _ in range(runs):
                await svc.record_run(v.id, completed=True, verified=True, duration_ms=10)
        await db.commit()
        return v.id


async def _task(sm, tid):
    async with sm() as db:
        return (await db.execute(select(m.Task).where(m.Task.id == tid))).scalar_one()


async def test_router_decline_fails_honestly_and_runs_nothing(env):
    sm, (ws, user) = env
    await activate(sm, ws, build_skill(irreversible=False, with_input=False), runs=1)
    prov = FakeProvider()
    orch = Orchestrator(sm, prov, Verifier(None), poll_s=0.05)
    orch.router = _FakeRouter(Route(None, reason="model_called_no_tool", model="fake"))
    tid = await orch.submit(ws, user, "Process the enquiry for Daniel Okafor", application="mini-crm")
    t = await _task(sm, tid)
    assert (t.state, t.error_class) == ("FAILED", "no_skill_match")
    assert t.plan["router"]["skill"] is None and t.plan["router"]["reason"] == "model_called_no_tool"
    assert prov.requests == []


async def test_router_unavailable_falls_back_to_local_matching_and_runs(env):
    sm, (ws, user) = env
    await activate(sm, ws, build_skill(irreversible=False, with_input=False), runs=1)
    prov = OkProvider()
    orch = Orchestrator(sm, prov, OkVerifier(None), poll_s=0.05)
    orch.router = _FakeRouter(ProviderUnavailable("Moss is down"))
    tid = await orch.submit(ws, user, "Process the enquiry for Daniel Okafor", application="mini-crm")
    await orch.wait(tid, 30)
    t = await _task(sm, tid)
    assert t.state == "COMPLETED" and t.report["verified"] is True
    assert t.plan["router"] == {"used": False, "fallback": "local matching", "error": "Moss is down"}


async def test_replan_after_provided_input_keeps_the_router_choice(env):
    sm, (ws, user) = env
    await activate(sm, ws, build_skill(irreversible=False, with_input=True), runs=1)
    prov = OkProvider()
    orch = Orchestrator(sm, prov, OkVerifier(None), poll_s=0.05)
    orch.router = _FakeRouter(Route("process-enquiry", {}, reason="tool_call", model="fake"))
    tid = await orch.submit(ws, user, "Process the customer enquiry", application="mini-crm")
    t = await _task(sm, tid)
    assert t.state == "WAITING_FOR_INPUT" and t.missing_inputs == ["customer_name"]
    await orch.provide_input(ws, user, tid, {"customer_name": "Mei Chen"})
    await orch.wait(tid, 30)
    t = await _task(sm, tid)
    assert t.state == "COMPLETED"
    # the earlier Moss choice is reused on re-plan; the router is not called a second time
    assert orch.router.calls == 1
    assert t.plan["router"]["reason"] == "reused"
