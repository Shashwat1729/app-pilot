"""Regression tests for safety guarantees that the happy-path e2e tests do not prove (no browser needed)."""
from __future__ import annotations

import asyncio
import io
import zipfile

import pytest
import pytest_asyncio
from sqlalchemy import select

from apppilot.core.errors import Forbidden, NotFound, ValidationFailed
from apppilot.db import models as m
from apppilot.db.session import create_all, make_engine, make_sessionmaker
from apppilot.execution.interfaces import (
    ProviderCapabilities,
    ProviderStatus,
    ProviderTask,
    StepResult,
)
from apppilot.learning.service import LearningService
from apppilot.orchestrator.service import Orchestrator
from apppilot.skills.matching import Candidate, rank
from apppilot.skills.package import export_package, inspect_package
from apppilot.skills.service import SkillService
from apppilot.skills.spec import Action, AppRef, Check, Execution, InputSpec, Skill, Step, Target, Verification
from apppilot.verification.engine import VerificationStatus, Verifier


def build_skill(*, irreversible: bool, slug: str = "process-enquiry", with_input: bool = True) -> Skill:
    steps = [Step(id="open", action=Action.NAVIGATE, value="/demo/crm/enquiries", evidence=["e1"], risk="LOW"),
             Step(id="save", action=Action.CLICK, target=Target(role="button", name="Save changes"), evidence=["e2"], risk="MEDIUM")]
    perms = ["browser_read", "browser_write"]
    if irreversible:
        steps.append(Step(id="send", action=Action.CLICK, target=Target(role="button", name="Send reply to customer"), evidence=["e3"],
                          risk="HIGH", irreversible=True))
        perms.append("browser_submit")
    return Skill(id=slug, name="Process customer enquiry", description="Update an enquiry in the CRM", applications=[AppRef(id="mini-crm")],
                 inputs=[InputSpec(name="customer_name", derived_from_demo="Priya Nair")] if with_input else [],
                 intent_phrases=["process customer enquiry"], execution=Execution(steps=steps), permissions=perms,
                 provenance={"source": "demonstration"})


class FakeProvider:
    """Never touches a browser. Reports step_started through the callback like a real provider."""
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
            await req.on_step_event("step_started", {"step_id": "send"})
        pt.last_started_step = "send"
        return pt

    async def get_task(self, tid): return self.tasks[tid]
    async def wait_for_completion(self, tid, timeout_s=None):
        await asyncio.sleep(timeout_s or 0.05)
        raise TimeoutError
    async def cancel_task(self, tid): return self.tasks[tid]
    async def get_trace(self, tid): return None
    async def get_artifacts(self, tid): return []


@pytest_asyncio.fixture
async def env(tmp_path):
    eng = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'h.sqlite').as_posix()}")
    await create_all(eng)
    sm = make_sessionmaker(eng)
    async with sm() as db:
        a, b = m.Workspace(name="a"), m.Workspace(name="b")
        db.add_all([a, b]); await db.flush()
        db.add(m.Application(workspace_id=a.id, slug="mini-crm", name="CRM", base_url="http://127.0.0.1:9", allowed_domains=["127.0.0.1"],
                             granted_permissions=["browser_read", "browser_write"], is_demo=False))
        await db.commit()
        ids = (a.id, b.id)
    yield sm, ids
    await eng.dispose()


async def activate(sm, ws, skill: Skill, runs: int = 0):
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


# ---- finding 1: restart safety -------------------------------------------------------------------
async def test_irreversible_step_started_but_not_finished_is_flagged_and_blocks_blind_retry(env):
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=True))
    prov = FakeProvider()
    orch = Orchestrator(sm, prov, Verifier(None), poll_s=0.05)
    tid = await orch.submit(ws, "usr_1", "Process customer enquiry for Priya Nair", application="mini-crm")
    async with sm() as db:
        t = (await db.execute(select(m.Task).where(m.Task.id == tid))).scalar_one()
        assert t.state == "WAITING_FOR_APPROVAL"  # irreversible step → human approval required
        ap = (await db.execute(select(m.Approval).where(m.Approval.subject_id == tid))).scalar_one()
    await orch.decide_approval(ws, "usr_1", ap.id, True)
    for _ in range(100):  # the step_started callback must have been persisted before the (hanging) step "ran"
        async with sm() as db:
            ex = (await db.execute(select(m.Execution).where(m.Execution.task_id == tid))).scalars().first()
        if ex and ex.irreversible_in_flight:
            break
        await asyncio.sleep(0.05)
    assert ex.irreversible_in_flight and ex.last_started_step == "send"
    await orch.shutdown()  # simulated crash while the irreversible step was mid-flight (no StepResult exists)
    orch2 = Orchestrator(sm, FakeProvider(), Verifier(None), poll_s=0.05)
    assert await orch2.recover() == 1
    with pytest.raises(Forbidden):
        await orch2.resolve_intervention(ws, "usr_1", tid, outcome="retry")
    t = await orch2.resolve_intervention(ws, "usr_1", tid, outcome="retry", acknowledge_irreversible=True)
    assert t.state == "WAITING_FOR_APPROVAL"  # the first approval covered one run
    async with sm() as db:
        again = (await db.execute(select(m.Approval).where(m.Approval.subject_id == tid, m.Approval.status == "PENDING"))).scalar_one()
    await orch2.decide_approval(ws, "usr_1", again.id, True)
    async with sm() as db:
        assert (await db.execute(select(m.Task).where(m.Task.id == tid))).scalar_one().state != "WAITING_FOR_APPROVAL"
    await orch2.shutdown()


async def test_persist_progress_uses_spec_not_results(env):
    sm, (ws, _) = env
    orch = Orchestrator(sm, FakeProvider(), Verifier(None))
    async with sm() as db:
        t = m.Task(workspace_id=ws, user_id="u", request="x", state="RUNNING"); db.add(t); await db.flush()
        ex = m.Execution(task_id=t.id, workspace_id=ws, provider="fake"); db.add(ex); await db.commit()
        tid, eid = t.id, ex.id
    pt = ProviderTask(id="p", provider="fake", status=ProviderStatus.RUNNING, last_started_step="send", steps=[])
    await orch._persist_progress(tid, eid, pt, 0, {"send"})
    async with sm() as db:
        assert (await db.execute(select(m.Execution.irreversible_in_flight).where(m.Execution.id == eid))).scalar_one() is True


async def test_recover_is_conservative_when_no_progress_was_recorded(env):
    sm, (ws, _) = env
    vid = await activate(sm, ws, build_skill(irreversible=True))
    async with sm() as db:
        t = m.Task(workspace_id=ws, user_id="u", request="x", state="RUNNING", skill_version_id=vid); db.add(t); await db.flush()
        db.add(m.Execution(task_id=t.id, workspace_id=ws, provider="fake")); await db.commit(); tid = t.id
    assert await Orchestrator(sm, FakeProvider(), Verifier(None)).recover() == 1
    async with sm() as db:
        assert (await db.execute(select(m.Execution.irreversible_in_flight).where(m.Execution.task_id == tid))).scalar_one() is True


# ---- finding 2: relevance floor ---------------------------------------------------------------------
def test_unrelated_request_is_not_relevant_even_with_perfect_priors():
    sk = build_skill(irreversible=False, with_input=False)
    r = rank("what's the weather in Paris", [Candidate(sk, "process-enquiry", "v1", runs=50, verified_successes=50)], application="mini-crm")[0]
    assert r.score > 0.30 and r.relevant is False  # priors alone would have cleared the old threshold


async def test_zero_input_reliable_skill_does_not_run_for_unrelated_request(env):
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=False, with_input=False), runs=50)
    prov = FakeProvider()
    orch = Orchestrator(sm, prov, Verifier(None))
    tid = await orch.submit(ws, "usr_1", "what's the weather in Paris", application="mini-crm")
    async with sm() as db:
        t = (await db.execute(select(m.Task).where(m.Task.id == tid))).scalar_one()
    assert t.state == "FAILED" and t.error_class == "no_skill_match" and prov.requests == []


# ---- finding 3: validation never auto-approves on real apps ---------------------------------------
class StubAdapter:
    def __init__(self): self.unseen_called = False
    async def reset(self, base_url): return False
    async def unseen_inputs(self, *a, **k):
        self.unseen_called = True
        return [{"customer_name": "Real Customer"}]
    async def ground_truth(self, *a, **k): return {}


async def test_validation_on_real_app_does_not_invent_records_or_auto_approve(env):
    sm, (ws, _) = env
    async with sm() as db:
        svc = SkillService(db, ws, "usr_1")
        sk = build_skill(irreversible=True)
        from apppilot.skills.spec import TestScenario
        sk.tests = [TestScenario(id="demonstration_replay", inputs={"customer_name": "Priya Nair"}, origin="demonstration")]
        _, v = await svc.create_draft(sk)
        prov, adapter = FakeProvider(), StubAdapter()

        async def fail_fast(tid, timeout_s=None):
            return prov.tasks[tid].model_copy(update={"status": ProviderStatus.NEEDS_APPROVAL, "error": "not approved"})
        prov.wait_for_completion = fail_fast  # type: ignore[method-assign]
        ls = LearningService(db, ws, "usr_1", prov, Verifier(None), adapter=adapter)
        rep = await ls.validate(v.id)
        assert adapter.unseen_called is False  # app is not a demo sandbox → no generated records
        assert prov.requests and all(r.approved_step_ids == [] for r in prov.requests)  # HIGH steps NOT auto-approved
        assert rep.passed is False


async def test_replay_only_evidence_cannot_promote_without_explicit_human_acceptance(env):
    sm, (ws, _) = env
    from apppilot.skills.spec import TestScenario
    async with sm() as db:
        sk = build_skill(irreversible=False)
        sk.tests = [TestScenario(id="demonstration_replay", inputs={"customer_name": "Priya Nair"}, origin="demonstration")]
        _, v = await SkillService(db, ws, "usr_1").create_draft(sk)

        class OkProv(FakeProvider):
            async def wait_for_completion(self, tid, timeout_s=None):
                return self.tasks[tid].model_copy(update={"status": ProviderStatus.SUCCEEDED, "steps": [
                    StepResult(step_id="open", action="navigate", status="ok")], "final_url": "http://127.0.0.1:9/"})

        class AlwaysVerified(Verifier):
            async def verify(self, skill, task, inputs, **kw):
                from apppilot.verification.engine import VerificationReport, VerificationStatus
                return VerificationReport(agent_reported_success=True, provider_status="SUCCEEDED", status=VerificationStatus.VERIFIED, confidence=1.0)

        ls = LearningService(db, ws, "usr_1", OkProv(), AlwaysVerified(None))
        rep = await ls.validate(v.id)
        assert rep.passed is False and any("Not promoted" in w for w in rep.warnings)
        _, v2 = await SkillService(db, ws, "usr_1").get_version(v.id)
        assert v2.status == "DRAFT"
        rep2 = await ls.validate(v.id, allow_replay_only=True)
        assert rep2.passed and any("WEAK EVIDENCE" in w for w in rep2.warnings)


# ---- finding 4: package format --------------------------------------------------------------------
def _rewrite(data: bytes, fn) -> bytes:
    zin = zipfile.ZipFile(io.BytesIO(data)); out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for i in zin.infolist():
            c = fn(i.filename, zin.read(i))
            if c is not None:
                z.writestr(c[0] if isinstance(c, tuple) else i.filename, c[1] if isinstance(c, tuple) else c)
    return out.getvalue()


def test_package_roundtrip_and_integrity():
    skill = build_skill(irreversible=True)
    data = export_package(skill)
    got, insp = inspect_package(data)
    assert insp.integrity_ok and got.id == skill.id and got.provenance.source == "import" and insp.high_risk_steps == ["send"]
    tampered = _rewrite(data, lambda n, c: c.replace(b"Save changes", b"Delete enquiry") if n.endswith("skill.yaml") else c)
    _, insp2 = inspect_package(tampered)
    assert insp2.integrity_ok is False and any("INTEGRITY" in w for w in insp2.warnings)


@pytest.mark.parametrize("mutate,why", [
    (lambda n, c: (n.replace(".skill/", ".skill/../"), c) if n.endswith("instructions.md") else c, "unsafe path"),
    (lambda n, c: (n.rsplit("/", 1)[0] + "/payload.py", b"print(1)") if n.endswith("instructions.md") else c, "executable"),
    (lambda n, c: (n.rsplit("/", 1)[0] + "/notes.txt", b"hi") if n.endswith("instructions.md") else c, "unexpected file"),
    (lambda n, c: ("other.skill/" + n.split("/", 1)[1], c) if n.endswith("instructions.md") else c, "single top-level"),
])
def test_malicious_packages_are_rejected(mutate, why):
    data = _rewrite(export_package(build_skill(irreversible=False)), mutate)
    with pytest.raises(ValidationFailed, match=why):
        inspect_package(data)


def test_manifest_skill_mismatch_is_flagged():
    data = _rewrite(export_package(build_skill(irreversible=False)),
                    lambda n, c: c.replace(b"version: 1.0.0", b"version: 9.9.9") if n.endswith("manifest.yaml") else c)
    _, insp = inspect_package(data)
    assert insp.integrity_ok is False


# ---- finding 5: permission denial & workspace isolation ------------------------------------------
async def test_missing_grant_denies_task_without_calling_provider(env):
    sm, (ws, _) = env
    async with sm() as db:
        app = (await db.execute(select(m.Application))).scalar_one()
        app.granted_permissions = ["browser_read"]  # no browser_write
        await db.commit()
    await activate(sm, ws, build_skill(irreversible=False))
    prov = FakeProvider()
    orch = Orchestrator(sm, prov, Verifier(None))
    tid = await orch.submit(ws, "usr_1", "Process customer enquiry for Priya Nair", application="mini-crm")
    async with sm() as db:
        t = (await db.execute(select(m.Task).where(m.Task.id == tid))).scalar_one()
    assert t.state == "FAILED" and t.error_class == "permission_failure" and "browser_write" in t.error and prov.requests == []


async def test_approvals_and_tasks_are_workspace_scoped(env):
    sm, (ws, other) = env
    await activate(sm, ws, build_skill(irreversible=True))
    orch = Orchestrator(sm, FakeProvider(), Verifier(None))
    tid = await orch.submit(ws, "usr_1", "Process customer enquiry for Priya Nair", application="mini-crm")
    async with sm() as db:
        ap = (await db.execute(select(m.Approval).where(m.Approval.subject_id == tid))).scalar_one()
    with pytest.raises(NotFound):
        await orch.decide_approval(other, "usr_9", ap.id, True)
    with pytest.raises(NotFound):
        await orch.cancel(other, "usr_9", tid)
    async with sm() as db:
        assert (await db.execute(select(m.Approval.status).where(m.Approval.id == ap.id))).scalar_one() == "PENDING"


# ---- verification: mock results can never verify; agent success alone is not enough -------------------------
async def test_mock_provider_result_is_never_verified():
    sk = build_skill(irreversible=False, with_input=False)
    mock_task = ProviderTask(id="m", provider="mock", status=ProviderStatus.SUCCEEDED, is_mock=True,
                             steps=[StepResult(step_id="open", action="navigate", status="ok")], final_url="http://127.0.0.1:9/")
    rep = await Verifier(None).verify(sk, mock_task, {})
    assert rep.status == VerificationStatus.UNVERIFIED and rep.requires_human is True


async def test_agent_success_without_independent_evidence_is_partial_not_verified():
    """A passing output check is not independent evidence: without an INDEPENDENT_KINDS check the task is PARTIAL."""
    sk = build_skill(irreversible=False, with_input=False)
    sk.verification = Verification(checks=[Check(id="out_email", kind="output_present", params={"output": "email"})])
    task = ProviderTask(id="p", provider="fake", status=ProviderStatus.SUCCEEDED,
                        steps=[StepResult(step_id="open", action="navigate", status="ok")], final_url="http://127.0.0.1:9/",
                        outputs={"email": "a@b.c"})
    rep = await Verifier(None).verify(sk, task, {})
    assert rep.status == VerificationStatus.PARTIAL and rep.requires_human is True
    assert rep.failed_checks == [] and rep.missing_evidence == []
