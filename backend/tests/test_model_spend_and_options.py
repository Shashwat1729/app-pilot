"""Spend on unusable model replies, and a router choice that contradicts the options a request names. Mock transport only."""
from datetime import date

import httpx
import pytest
from sqlalchemy import select

from apppilot.core.errors import ProviderUnavailable, ValidationFailed
from apppilot.db import models as m
from apppilot.db.usage import model_spend_usd
from apppilot.documents.categorize_llm import suggest_category
from apppilot.execution.interfaces import ProviderStatus, ProviderTask
from apppilot.inference.moss import MossInferenceProvider
from apppilot.inference.moss_router import MossSkillRouter
from apppilot.orchestrator.service import Orchestrator
from apppilot.providers.moss_http import MossHttp
from apppilot.skills.params import resolve
from apppilot.skills.spec import Check, InputSpec
from apppilot.verification.engine import Evidence, Verifier
from tests.test_matching_params import mk
from tests.test_orchestrator_routing import OkProvider, OkVerifier, activate, build_skill, env  # noqa: F401  (env is a fixture)

HAIKU = "anthropic/claude-haiku-5.5"
USAGE = {"input_tokens": 1000, "output_tokens": 100}
CUT_SHORT = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": [], "usage": USAGE}


def http(body):
    return MossHttp("pid", "moss_k", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)), max_retries=0)


def text_reply(text):
    return {"status": "completed", "usage": USAGE, "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [CUT_SHORT, {"status": "completed", "output": 5, "usage": USAGE}])
async def test_an_unusable_routing_reply_that_reports_usage_is_recorded(env, body):  # noqa: F811
    sm, (ws, user) = env
    await activate(sm, ws, build_skill(with_input=False), runs=1)
    orch = Orchestrator(sm, OkProvider(), OkVerifier(None), poll_s=0.05)
    orch.router = MossSkillRouter(http(body), model=HAIKU)
    tid = await orch.submit(ws, user, "Process the enquiry for Daniel Okafor", application="mini-crm")
    await orch.wait(tid, 30)
    async with sm() as db:
        rows = (await db.execute(select(m.UsageRecord).where(m.UsageRecord.kind == "routing"))).scalars().all()
        assert [(r.task_id, r.units["input_tokens"]) for r in rows] == [(tid, 1000)]
        assert await model_spend_usd(db, ws) > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("body,error", [(CUT_SHORT, ProviderUnavailable), (text_reply('{"category": "Cars"}'), ValidationFailed)])
async def test_the_categorizer_counts_a_rejected_reply(body, error):
    spend: list = []
    with pytest.raises(error):
        await suggest_category(MossInferenceProvider(http(body), model=HAIKU), "Zed Traders", usage_log=spend)
    assert len(spend) == 1 and spend[0] > 0


@pytest.mark.asyncio
async def test_a_semantic_check_counts_a_cut_short_reply():
    ev = Evidence(body_text="Ticket T-1 is Resolved")
    verifier = Verifier(None, inference=MossInferenceProvider(http(CUT_SHORT), model=HAIKU))
    check = Check(id="holds", kind="semantic", params={"claim": "the ticket is resolved"})
    result = await verifier._semantic(check, check.params, ProviderTask(id="t", provider="x", status=ProviderStatus.SUCCEEDED), ev)
    assert result.passed is None
    assert [c["input_tokens"] for c in ev.model_calls] == [1000] and ev.model_calls[0]["cost_usd"] > 0


@pytest.mark.asyncio
async def test_a_reply_without_usage_records_nothing():
    spend: list = []
    with pytest.raises(ProviderUnavailable):
        await suggest_category(MossInferenceProvider(http({"status": "incomplete", "output": []}), model=HAIKU), "Zed", usage_log=spend)
    assert spend == []


def status_skill():
    return mk("set-status", "Set status", "Set a ticket status",
              inputs=[InputSpec(name="status", type="enum", enum=["Open", "Pending", "Resolved"])])


@pytest.mark.parametrize("request_text,suggestion,value", [
    ("move the open ticket out of pending", "Resolved", None),      # names two options, router picks a third: ask
    ("change it from Open to Resolved", "Resolved", "Resolved"),    # router picks one of the named options
    ("close the open ticket", "Resolved", None),                    # one option named, router picks another: ask
    ("close the ticket", "Resolved", "Resolved"),                   # none named: the router may infer
])
def test_a_router_option_must_be_among_those_the_request_names(request_text, suggestion, value):
    res = resolve(status_skill(), request_text, today=date(2026, 1, 15), suggested={"status": suggestion})
    assert res.values.get("status") == value
    assert res.needs_confirmation == ([] if value else ["status"])
