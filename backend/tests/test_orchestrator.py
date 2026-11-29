"""Orchestrator end-to-end in real Chromium: NL request → skill → run → independent verification."""
from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from apppilot.core.errors import ProviderUnavailable
from apppilot.db import models as m
from apppilot.db.session import create_all, make_engine, make_sessionmaker
from apppilot.execution.playwright_provider import PlaywrightProvider
from apppilot.inference.moss_router import Route
from apppilot.learning.extraction import ExtractionOptions, extract_skill
from apppilot.orchestrator.service import Orchestrator
from apppilot.skills.service import SkillService
from apppilot.verification.engine import Verifier
from tests.test_pipeline_core import record_demo

pytestmark = pytest.mark.browser


@pytest_asyncio.fixture
async def world(runtime, demo_server, tmp_path, tmp_artifacts):
    eng = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'db.sqlite').as_posix()}")
    await create_all(eng)
    sm = make_sessionmaker(eng)
    async with sm() as db:
        ws = m.Workspace(name="w"); db.add(ws); await db.flush()
        user = m.User(workspace_id=ws.id, name="u"); db.add(user); await db.flush()
        db.add(m.Application(workspace_id=ws.id, slug="mini-crm", name="Mini CRM", base_url=demo_server, allowed_domains=["127.0.0.1"],
                             granted_permissions=["browser_read", "browser_write"], is_demo=True))
        trace = await record_demo(runtime, demo_server, "Priya Nair")
        skill, _ = extract_skill(trace, ExtractionOptions(skill_id="process-enquiry", name="Process customer enquiry",
                                                          application_id="mini-crm", param_names={"Search enquiries": "customer_name"}))
        svc = SkillService(db, ws.id, user.id)
        _, v = await svc.create_draft(skill)
        await svc.record_validation(v.id, passed=True, report={"note": "test fixture"})
        await svc.approve_and_activate(v.id)
        await db.commit()
        ids = (ws.id, user.id)
    provider = PlaywrightProvider(runtime, tmp_artifacts)
    orch = Orchestrator(sm, provider, Verifier(runtime), poll_s=0.1)
    yield orch, sm, ids, demo_server
    await orch.shutdown()
    await eng.dispose()


async def _task(sm, tid):
    async with sm() as db:
        return (await db.execute(select(m.Task).where(m.Task.id == tid))).scalar_one()


async def test_nl_request_runs_and_is_independently_verified(world):
    orch, sm, (ws, user), base = world
    tid = await orch.submit(ws, user, 'Process the enquiry for Daniel Okafor, category Technical, status In progress, with the note "Escalated to tier 2"')
    await orch.wait(tid, 90)
    t = await _task(sm, tid)
    assert t.state == "COMPLETED", (t.state, t.error, t.plan.get("selected"))
    assert t.report["verified"] is True and t.report["verification_status"] == "VERIFIED"
    truth = httpx.get(f"{base}/demo/crm/__oracle/enquiries", params={"customer": "Daniel Okafor"}).json()[0]
    assert (truth["category"], truth["status"], truth["notes"]) == ("Technical", "In progress", ["Escalated to tier 2"])
    assert t.outputs["customer_email"] == truth["email"]
    async with sm() as db:
        v = (await db.execute(select(m.SkillVersion))).scalar_one()
        assert (v.runs, v.verified_successes) == (1, 1)
        states = [e.data["to"] for e in (await db.execute(select(m.ExecutionEvent).where(m.ExecutionEvent.type == "transition"))).scalars()]
    assert states == ["CREATED", "PLANNING", "RUNNING", "VERIFYING", "COMPLETED"]


async def test_missing_input_is_asked_not_guessed_then_resumes(world):
    orch, sm, (ws, user), base = world
    tid = await orch.submit(ws, user, "Process the enquiry for Mei Chen, category Sales, status Resolved")
    t = await _task(sm, tid)
    assert t.state == "WAITING_FOR_INPUT" and t.missing_inputs == ["note"]
    assert httpx.get(f"{base}/demo/crm/__oracle/enquiries", params={"customer": "Mei Chen"}).json()[0]["notes"] == []  # nothing executed
    await orch.provide_input(ws, user, tid, {"note": "Sent pricing deck"})
    await orch.wait(tid, 90)
    assert (await _task(sm, tid)).state == "COMPLETED"


async def test_no_matching_skill_fails_honestly(world):
    orch, sm, (ws, user), _ = world
    tid = await orch.submit(ws, user, "Compare the laptop and the tablet by price")
    t = await _task(sm, tid)
    assert t.state == "FAILED" and t.error_class == "no_skill_match"


async def test_unsatisfied_permissions_deny_and_approval_flow(world):
    orch, sm, (ws, user), base = world
    orch.approval_policy = "medium_and_high"
    tid = await orch.submit(ws, user, 'Process the enquiry for Daniel Okafor, category Billing, status Resolved, note "Refund"')
    t = await _task(sm, tid)
    if t.state == "WAITING_FOR_APPROVAL":
        assert httpx.get(f"{base}/demo/crm/__oracle/enquiries", params={"customer": "Daniel Okafor"}).json()[0]["status"] != "Resolved"
        async with sm() as db:
            ap = (await db.execute(select(m.Approval).where(m.Approval.subject_id == tid))).scalar_one()
        await orch.decide_approval(ws, user, ap.id, True)
        await orch.wait(tid, 90)
        assert (await _task(sm, tid)).state == "COMPLETED"
    else:
        pytest.fail(f"expected task state WAITING_FOR_APPROVAL, got {t.state}")


async def test_cancel_before_run_and_restart_recovery(world):
    orch, sm, (ws, user), _ = world
    tid = await orch.submit(ws, user, "Process the enquiry for Mei Chen, category Sales, status Resolved")
    assert (await orch.cancel(ws, user, tid)).state == "CANCELLED"
    # simulate a crash: a RUNNING task with no live worker
    async with sm() as db:
        t = m.Task(workspace_id=ws, user_id=user, request="x", state="RUNNING"); db.add(t); await db.flush()
        db.add(m.Execution(task_id=t.id, workspace_id=ws, provider="playwright", irreversible_in_flight=True))
        await db.commit(); crashed = t.id
    assert await orch.recover() == 1
    t = await _task(sm, crashed)
    assert t.state == "NEEDS_INTERVENTION"
    from apppilot.core.errors import Forbidden
    with pytest.raises(Forbidden):
        await orch.resolve_intervention(ws, user, crashed, outcome="retry")


async def test_validation_on_unseen_records_promotes_to_tested(runtime, demo_server, tmp_path, tmp_artifacts):
    from apppilot.learning.adapters import OracleAdapter
    from apppilot.learning.service import LearningService
    eng = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'v.sqlite').as_posix()}")
    await create_all(eng)
    sm = make_sessionmaker(eng)
    async with sm() as db:
        ws = m.Workspace(name="w"); db.add(ws); await db.flush()
        db.add(m.Application(workspace_id=ws.id, slug="mini-crm", name="Mini CRM", base_url=demo_server, allowed_domains=["127.0.0.1"],
                             granted_permissions=["browser_read", "browser_write"], is_demo=True))
        trace = await record_demo(runtime, demo_server, "Priya Nair")
        svc = LearningService(db, ws.id, "usr_x", PlaywrightProvider(runtime, tmp_artifacts), Verifier(runtime),
                              adapter=OracleAdapter({"records_url": "/demo/crm/__oracle/enquiries", "entity_field": "customer",
                                                     "output_fields": {"email": "email", "phone": "phone"}, "reset_url": "/demo/__reset"}))
        demo, v, rep = await svc.learn_from_trace(trace, ExtractionOptions(skill_id="process-enquiry", name="Process customer enquiry",
                                                                           application_id="mini-crm", param_names={"Search enquiries": "customer_name"}))
        assert v.status == "DRAFT" and demo.skill_version_id == v.id
        vrep = await svc.validate(v.id, unseen=2)
        assert vrep.passed, [(r.id, r.detail) for r in vrep.results]
        assert vrep.unseen_tested == 2 and any(r.ground_truth_match for r in vrep.results)
        await db.refresh(v)
        assert v.status == "TESTED"
    await eng.dispose()


class _FakeRouter:
    def __init__(self, result):
        self.result, self.calls = result, 0

    async def route(self, request, skills, *, today=None):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def test_router_choice_runs_a_paraphrase_and_is_still_verified(world):
    orch, sm, (ws, user), base = world
    orch.router = _FakeRouter(Route("process-enquiry", {"customer_name": "Daniel Okafor"}, reason="tool_call", model="fake"))
    tid = await orch.submit(ws, user, 'Sort out what Daniel Okafor sent in: category Technical, status In progress, with the note "Escalated to tier 2"')
    await orch.wait(tid, 90)
    t = await _task(sm, tid)
    assert t.state == "COMPLETED", (t.state, t.error, t.plan)
    assert t.plan["router"]["skill"] == "process-enquiry" and t.plan["input_sources"]["customer_name"] == "moss_router"
    assert t.report["verification_status"] == "VERIFIED"
    truth = httpx.get(f"{base}/demo/crm/__oracle/enquiries", params={"customer": "Daniel Okafor"}).json()[0]
    assert truth["status"] == "In progress"


async def test_router_none_rejects_even_when_words_overlap_and_errors_fall_back(world):
    orch, sm, (ws, user), _ = world
    request = "Delete the customer enquiry for Daniel Okafor"
    orch.router = _FakeRouter(Route(None, reason="model_called_no_tool", model="fake"))
    t = await _task(sm, await orch.submit(ws, user, request))
    assert (t.state, t.error_class) == ("FAILED", "no_skill_match") and t.plan["router"]["skill"] is None
    orch.router = _FakeRouter(ProviderUnavailable("Moss is down"))
    t = await _task(sm, await orch.submit(ws, user, "Process the enquiry for Daniel Okafor"))
    assert t.plan["router"] == {"used": False, "fallback": "local matching", "error": "Moss is down"}
    assert t.plan["selected"]["skill"] == "process-enquiry"
