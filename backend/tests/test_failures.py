"""Failure scenarios against real Chromium: missing UI element, unreachable network,
timeout, wrong page state, blocked domain, and that each is classified correctly and never reported as success."""
from __future__ import annotations

import pytest

from apppilot.execution.interfaces import ProviderStatus, TaskRequest
from apppilot.execution.playwright_provider import PlaywrightProvider
from apppilot.learning.failures import classify
from apppilot.skills.spec import Action, Execution, Skill, Step, Target

pytestmark = pytest.mark.browser


def skill(*steps: Step) -> Skill:
    return Skill(id="fail-skill", name="Failure skill", version="1.0.0", execution=Execution(steps=list(steps)),
                 permissions=["browser_read"], provenance={"source": "demonstration"})


def nav(path: str = "/demo/crm/enquiries") -> Step:
    return Step(id="nav", action=Action.NAVIGATE, value=path, evidence=["e1"])


async def run(runtime, tmp_artifacts, base: str, sk: Skill, hosts=("127.0.0.1",), timeout_s: int = 30):
    p = PlaywrightProvider(runtime, tmp_artifacts)
    t = await p.create_task(TaskRequest(skill=sk, base_url=base, allowed_hosts=list(hosts), timeout_s=timeout_s))
    return await p.wait_for_completion(t.id, timeout_s + 20)


async def test_missing_ui_element_fails_and_is_classified(runtime, demo_server, tmp_artifacts):
    sk = skill(nav(), Step(id="click_gone", action=Action.CLICK, target=Target(role="button", name="Does not exist"), timeout_ms=800, evidence=["e2"]))
    t = await run(runtime, tmp_artifacts, demo_server, sk)
    assert t.status == ProviderStatus.FAILED and t.error_code == "element_not_found"
    assert [s.status for s in t.steps][-1] == "failed"
    assert classify(t.error_code, action="click") == "element_identification_failure"
    assert classify(t.error_code, action="click", previously_succeeded=True) == "application_change"


async def test_unreachable_network_is_navigation_failure_not_success(runtime, tmp_artifacts):
    t = await run(runtime, tmp_artifacts, "http://127.0.0.1:9", skill(nav("/x")), timeout_s=20)
    assert t.status == ProviderStatus.FAILED and t.error
    assert classify(t.error_code, action="navigate") in {"navigation_failure", "tool_failure"}


async def test_wrong_page_state_is_state_mismatch(runtime, demo_server, tmp_artifacts):
    sk = skill(nav(), Step(id="expect", action=Action.ASSERT_TEXT, value="This text is not on the page", timeout_ms=800, evidence=["e2"]))
    t = await run(runtime, tmp_artifacts, demo_server, sk)
    assert t.status == ProviderStatus.FAILED and t.error_code == "assertion_failed"
    assert classify(t.error_code) == "state_mismatch"


async def test_overall_timeout_is_reported_as_timeout(runtime, demo_server, tmp_artifacts):
    sk = skill(nav(), Step(id="slow", action=Action.CLICK, target=Target(role="button", name="Never appears"), timeout_ms=60_000, evidence=["e2"]))
    t = await run(runtime, tmp_artifacts, demo_server, sk, timeout_s=2)
    assert t.status == ProviderStatus.TIMED_OUT and t.error_code == "timeout"
    assert classify(t.error_code) == "timeout"


async def test_domain_outside_allowlist_is_blocked(runtime, demo_server, tmp_artifacts):
    t = await run(runtime, tmp_artifacts, demo_server, skill(nav("http://example.org/")))
    assert t.status != ProviderStatus.SUCCEEDED
    assert "example.org" in (t.error or "") or t.error_code in {"domain_blocked", "permission_denied", "navigation_error"}


async def test_step_postcondition_is_enforced_at_run_time(runtime, demo_server, tmp_artifacts):
    from apppilot.skills.spec import Check

    ok = skill(Step(id="nav", action=Action.NAVIGATE, value="/demo/crm/enquiries", evidence=["e1"],
                    postcondition=Check(id="p", kind="url_matches", params={"pattern": "/demo/crm/enquiries"})))
    assert (await run(runtime, tmp_artifacts, demo_server, ok)).status == ProviderStatus.SUCCEEDED
    bad = skill(Step(id="nav", action=Action.NAVIGATE, value="/demo/crm/enquiries", evidence=["e1"],
                     postcondition=Check(id="p", kind="text_contains", params={"value": "text that is never rendered"}), timeout_ms=800))
    t = await run(runtime, tmp_artifacts, demo_server, bad)
    assert t.status == ProviderStatus.FAILED and "postcondition failed" in (t.error or "")
