"""Regression tests for the second 2026-11-28 fix round: model spend, one approval rule, retry approval, router values, parked receipts."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select
from test_documents import FakeEngine, receipt
from test_hardening import FakeProvider, activate, build_skill, env  # noqa: F401 - env is a fixture

from apppilot.api import routes_tasks
from apppilot.api.deps import Ctx
from apppilot.core.errors import Forbidden, ValidationFailed
from apppilot.db import models as m
from apppilot.db.usage import model_spend_usd, model_usage, over_budget
from apppilot.documents import inbox
from apppilot.execution.interfaces import ProviderStatus, ProviderTask
from apppilot.inference.interfaces import InferenceCapabilities, InferenceResult, Usage
from apppilot.inference.moss_router import Route, _stated
from apppilot.orchestrator.service import Orchestrator
from apppilot.security.permissions import evaluate
from apppilot.skills.params import resolve
from apppilot.skills.spec import Action, Check, Execution, InputSpec, Skill, Step, Target, Verification
from apppilot.verification.engine import Verifier


def _skill(*steps: Step, inputs: list[InputSpec] | None = None) -> Skill:
    return Skill(id="r-two", name="Round two", inputs=inputs or [], execution=Execution(steps=list(steps)))


# ---- one approval rule -------------------------------------------------------------------------
def test_policy_asks_approval_for_every_step_the_runner_gates():
    high_read = Step(id="read", action=Action.EXTRACT_TEXT, target=Target(test_id="total"), output="total", risk="HIGH", evidence=["e"])
    medium_read = Step(id="look", action=Action.NAVIGATE, value="/x", risk="MEDIUM", evidence=["e"])
    for policy in ("high_only", "medium_and_high"):
        d = evaluate(_skill(high_read, medium_read), granted=["browser_read"], allowed_domains=[], base_url_host=None, approval_policy=policy)
        assert [i.step_id for i in d.approval_items] == ["read"], policy


# ---- retry -------------------------------------------------------------------------------------
async def test_retry_does_not_reuse_the_earlier_approval(env):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=True))
    orch = Orchestrator(sm, FakeProvider(), Verifier(None), poll_s=0.05)
    tid = await orch.submit(ws, "usr_1", "Process customer enquiry for Priya Nair", application="mini-crm")

    async def approvals() -> list[m.Approval]:
        async with sm() as db:
            return list((await db.execute(select(m.Approval).where(m.Approval.subject_id == tid).order_by(m.Approval.status))).scalars())

    await orch.decide_approval(ws, "usr_1", (await approvals())[0].id, True)
    await orch.shutdown()
    orch2 = Orchestrator(sm, FakeProvider(), Verifier(None), poll_s=0.05)
    await orch2.recover()
    t = await orch2.resolve_intervention(ws, "usr_1", tid, outcome="retry", acknowledge_irreversible=True)
    assert t.state == "WAITING_FOR_APPROVAL"
    assert [a.status for a in await approvals()] == ["PENDING", "SUPERSEDED"]
    assert not orch2.provider.requests  # nothing runs before the new decision
    await orch2.shutdown()


async def test_only_an_admin_may_accept_a_repeated_irreversible_step():
    body = routes_tasks.InterventionIn(outcome="retry", acknowledge_irreversible=True)
    with pytest.raises(Forbidden, match="administrator"):
        await routes_tasks.intervene("tsk_x", body, request=None, ctx=Ctx(ws="w", user="u", role="member"))  # type: ignore[arg-type]


# ---- model spend and the soft cap ----------------------------------------------------------------
class PricedRouter:
    def __init__(self) -> None:
        self.calls = 0

    async def route(self, request, skills, *, today=None):
        self.calls += 1
        return Route("process-enquiry", model="m", input_tokens=10, output_tokens=2, cost_usd=0.002)


async def test_router_spend_is_recorded_and_the_cap_falls_back_to_local_matching(env):  # noqa: F811
    sm, (ws, _) = env
    await activate(sm, ws, build_skill(irreversible=False))
    router = PricedRouter()
    orch = Orchestrator(sm, FakeProvider(), Verifier(None), poll_s=0.05, router=router, moss_budget_usd=0.002)  # type: ignore[arg-type]
    first = await orch.submit(ws, "usr_1", "Process customer enquiry for Priya Nair", application="mini-crm")
    second = await orch.submit(ws, "usr_1", "Process customer enquiry for Mei Chen", application="mini-crm")
    async with sm() as db:
        rows = list((await db.execute(select(m.UsageRecord).where(m.UsageRecord.kind == "routing"))).scalars())
        plans = {t.id: t.plan for t in (await db.execute(select(m.Task))).scalars()}
    await orch.shutdown()
    assert router.calls == 1 and [(r.task_id, r.cost_usd) for r in rows] == [(first, 0.002)]
    assert plans[second]["router"]["reason"] == "budget_exceeded" and plans[second]["selected"]["skill"] == "process-enquiry"


async def test_spend_total_counts_model_calls_only(env):  # noqa: F811
    sm, (ws, other) = env
    async with sm() as db:
        db.add(model_usage(ws, None, "verification", {"provider": "moss", "cost_usd": 0.5}))
        db.add(model_usage(ws, None, "routing", {"provider": "moss", "cost_usd": None}))  # unpriced model: adds nothing
        db.add(model_usage(other, None, "routing", {"provider": "moss", "cost_usd": 9.0}))
        db.add(m.UsageRecord(workspace_id=ws, provider="p", kind="execution", cost_usd=7.0))
        await db.commit()
        assert await model_spend_usd(db, ws) == 0.5
        assert await over_budget(db, ws, 0.5) and not await over_budget(db, ws, 0.51) and not await over_budget(db, ws, None)


class Model:
    capabilities = InferenceCapabilities(generative=True, json_mode=True, reports_cost=False)

    def __init__(self, error: Exception | None = None) -> None:
        self.calls, self.error = 0, error

    async def complete(self, system, prompt, *, json_schema=None):
        self.calls += 1
        if self.error:
            raise self.error
        return InferenceResult(text='{"holds": true, "evidence_quote": "Resolved by agent"}', provider="moss",
                               usage=Usage(input_tokens=5, output_tokens=1, cost_usd=0.001))


def _semantic_case() -> tuple[Skill, ProviderTask]:
    skill = _skill(Step(id="open", action=Action.NAVIGATE, value="/x", evidence=["e"]))
    skill.verification = Verification(checks=[Check(id="s", kind="semantic", params={"claim": "done"})])
    return skill, ProviderTask(id="t", provider="playwright", status=ProviderStatus.SUCCEEDED, outputs={"note": "Resolved by agent"})


async def test_semantic_check_reports_its_usage_and_stops_at_the_cap():
    skill, task = _semantic_case()
    model = Model()
    report = await Verifier(None, inference=model).verify(skill, task, {}, base_url="http://127.0.0.1")
    assert [c["cost_usd"] for c in report.model_calls] == [0.001]
    capped = await Verifier(None, inference=model).verify(skill, task, {}, base_url="http://127.0.0.1", allow_model=False)
    assert model.calls == 1 and capped.checks[0].passed is None and not capped.verified and not capped.model_calls


async def test_reply_that_breaks_the_schema_is_inconclusive_not_a_crash():
    skill, task = _semantic_case()
    report = await Verifier(None, inference=Model(ValidationFailed("bad shape"))).verify(skill, task, {}, base_url="http://127.0.0.1")
    assert report.checks[0].passed is None and not report.verified


# ---- router values -------------------------------------------------------------------------------
def test_router_option_that_contradicts_the_request_is_put_to_the_user():
    status = InputSpec(name="status", type="enum", enum=["Open", "Resolved", "Not Resolved"])
    skill = _skill(Step(id="open", action=Action.NAVIGATE, value="/x", evidence=["e"]), inputs=[status])

    def pick(request: str, suggested: str) -> str | None:
        r = resolve(skill, request, suggested={"status": suggested})
        assert r.missing == ([] if "status" in r.values else ["status"])
        return r.values.get("status")

    assert pick("mark it not resolved", "Resolved") is None  # the request says the opposite
    assert pick("close the open ticket", "Resolved") is None  # "open" may only describe the ticket: ask, do not write Open
    assert pick("mark it not resolved", "Not Resolved") == "Not Resolved"  # the inner word is not a second option
    assert pick("close it", "Resolved") == "Resolved"  # nothing named: the router's reading stands
    assert pick("reopen it: was Resolved, now Open", "Open") == "Open"  # two named: the router decides
    assert pick('add note "was open" then close it', "Resolved") == "Resolved"  # quoted text names nothing
    assert resolve(skill, "close the open ticket", provided={"status": "Resolved"}, suggested={"status": "Resolved"}).values == {"status": "Resolved"}


def test_router_booleans_are_not_accepted():
    spec = InputSpec(name="notify", type="boolean")
    assert _stated(spec, True, "do not notify the customer", date(2026, 11, 28))[0] is False


# ---- parked receipts -----------------------------------------------------------------------------
def test_parked_photo_is_not_read_again_until_it_changes(tmp_path, monkeypatch):
    reads: list[str] = []

    class Counting(FakeEngine):
        def read(self, image):
            reads.append(image.name)
            return super().read(image)

    photo = tmp_path / "c.png"
    photo.write_bytes(b"C")
    engine = Counting({"c.png": receipt(date="Date: 03/04/2026")})
    sent: list[dict] = []
    monkeypatch.setattr(inbox, "submit", lambda api, i, **k: sent.append(i) or {"state": "COMPLETED", "id": "t1"})
    ledger = tmp_path / ".l.json"

    first = inbox.run_once(tmp_path, inbox.Ledger(ledger), "http://x", engine)
    again = inbox.run_once(tmp_path, inbox.Ledger(ledger), "http://x", engine)
    assert reads == ["c.png"] and again == [{"source": "c.png", "result": "NEEDS_REVIEW", "reasons": first[0]["reasons"]}]
    photo.write_bytes(b"C2")
    engine.by_file["c.png"] = receipt()  # the re-shot is readable, and is not treated as a duplicate of the parked one
    assert inbox.run_once(tmp_path, inbox.Ledger(ledger), "http://x", engine)[0]["result"] == "SUBMITTED" and len(sent) == 1


def test_photo_parked_only_because_ocr_was_missing_is_read_later(tmp_path):
    (tmp_path / "a.png").write_bytes(b"A")
    ledger = tmp_path / ".l.json"
    assert inbox.run_once(tmp_path, inbox.Ledger(ledger), "http://x", None)[0]["result"] == "NEEDS_REVIEW"
    later = inbox.run_once(tmp_path, inbox.Ledger(ledger), "http://x", FakeEngine({"a.png": receipt()}), dry_run=True)
    assert later[0]["result"] == "WOULD_SUBMIT"
