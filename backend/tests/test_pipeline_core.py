"""Records a real demonstration in Chromium against the Mini CRM, extracts a skill, replays it."""
from __future__ import annotations

import httpx
import pytest

from apppilot.execution.interfaces import ProviderStatus, TaskRequest
from apppilot.execution.playwright_provider import PlaywrightProvider
from apppilot.learning.extraction import ExtractionOptions, extract_skill
from apppilot.observation.recorder import DemonstrationRecorder
from apppilot.skills.spec import Target
from apppilot.skills.validation import validate_skill

pytestmark = pytest.mark.browser


async def record_demo(runtime, base: str, who: str):
    s = await runtime.new_session()
    rec = DemonstrationRecorder(s, application="mini-crm", intent="Process a customer enquiry")
    await rec.start(f"{base}/demo/crm/enquiries")
    await s.fill(Target(label="Search enquiries"), who)
    await s.click(Target(role="button", name="Search"))
    await s.click(Target(role="link", name=who))
    await _alt_click(s, "customer-email")
    await _alt_click(s, "customer-phone")
    await s.select(Target(label="Category"), "Billing")
    await s.select(Target(label="Status"), "Resolved")
    await s.fill(Target(label="Note"), "Called customer and fixed invoice")
    await s.click(Target(role="button", name="Save changes"))
    trace = await rec.stop()
    await s.close()
    return trace


async def _alt_click(s, testid: str):
    async def f():
        p = await s._page()
        await p.get_by_test_id(testid).click(modifiers=["Alt"])
    await s._wrap(f())


async def test_record_extract_validate_replay(runtime, demo_server, tmp_artifacts):
    trace = await record_demo(runtime, demo_server, "Priya Nair")
    kinds = [e.action.type.value for e in trace.events if e.action]
    assert kinds[0] == "navigate" and "extract_text" in kinds and kinds.count("select") == 2

    skill, rep = extract_skill(trace, ExtractionOptions(skill_id="process-enquiry", name="Process enquiry",
                                                      application_id="mini-crm", param_names={"Search enquiries": "customer_name"}))
    assert rep.evidence_coverage == 1.0
    names = {i.name for i in skill.inputs}
    assert {"customer_name", "category", "status", "note"} <= names
    link = next(s for s in skill.execution.steps if s.action.value == "click" and s.target.role == "link")
    assert link.target.name == "{{customer_name}}"
    assert {o.name for o in skill.expected_outputs} == {"customer_email", "customer_phone"}
    v = validate_skill(skill)
    assert v.ok, v.errors

    # replay against a record never seen in the demonstration
    provider = PlaywrightProvider(runtime, tmp_artifacts)
    t = await provider.create_task(TaskRequest(
        skill=skill, base_url=demo_server, allowed_hosts=["127.0.0.1"],
        inputs={"customer_name": "Daniel Okafor", "category": "Technical", "status": "In progress", "note": "Escalated to tier 2"}))
    t = await provider.wait_for_completion(t.id, 60)
    assert t.status == ProviderStatus.SUCCEEDED, (t.error, [(s.step_id, s.error) for s in t.steps])
    truth = httpx.get(f"{demo_server}/demo/crm/__oracle/enquiries", params={"customer": "Daniel Okafor"}).json()[0]
    assert t.outputs["customer_email"] == truth["email"]
    assert (truth["category"], truth["status"], truth["notes"]) == ("Technical", "In progress", ["Escalated to tier 2"])


async def test_independent_verification(runtime, demo_server, tmp_artifacts):
    from apppilot.verification.engine import VerificationStatus, Verifier
    trace = await record_demo(runtime, demo_server, "Priya Nair")
    skill, _ = extract_skill(trace, ExtractionOptions(skill_id="process-enquiry", name="Process enquiry", application_id="mini-crm",
                                                      param_names={"Search enquiries": "customer_name"}))
    provider = PlaywrightProvider(runtime, tmp_artifacts)
    inputs = {"customer_name": "Mei Chen", "category": "Sales", "status": "Resolved", "note": "Sent pricing deck"}
    t = await provider.wait_for_completion((await provider.create_task(TaskRequest(skill=skill, base_url=demo_server, allowed_hosts=["127.0.0.1"], inputs=inputs))).id, 60)
    v = Verifier(runtime)
    rep = await v.verify(skill, t, inputs, base_url=demo_server, allowed_hosts=["127.0.0.1"])
    assert rep.status == VerificationStatus.VERIFIED, rep.model_dump()
    assert rep.agent_reported_success and rep.provider_status == "SUCCEEDED"

    # forge a wrong request: state the page does not show → must NOT verify
    rep2 = await v.verify(skill, t, {**inputs, "status": "Pending"}, base_url=demo_server, allowed_hosts=["127.0.0.1"])
    assert rep2.status == VerificationStatus.FAILED and rep2.failed_checks
