"""Regression tests for the 2026-11-28 backend review."""
from __future__ import annotations

from datetime import date

import pytest

from apppilot.api.routes_learn import start_url_for
from apppilot.core.errors import ValidationFailed
from apppilot.core.redaction import redact_text
from apppilot.documents.inbox import items_from_folder
from apppilot.execution.interfaces import ProviderStatus, ProviderTask
from apppilot.execution.runner import host_allowed
from apppilot.inference.interfaces import InferenceCapabilities, InferenceResult, Usage
from apppilot.inference.moss_router import _stated
from apppilot.skills.params import resolve
from apppilot.skills.spec import Action, Check, Execution, InputSpec, OutputSpec, Skill, Step, Verification
from apppilot.verification.engine import Evidence, VerificationStatus, Verifier


@pytest.mark.parametrize("requested", [
    "file:///C:/app/.env", "file://127.0.0.1/c$/app/.env", "data:text/html,hi", "javascript:alert(1)", "http://evil.test/x", "//evil.test/x",
])
def test_demonstration_start_url_stays_on_the_application(requested):
    with pytest.raises(ValidationFailed):
        start_url_for("http://127.0.0.1:8000", ["127.0.0.1"], requested)


def test_demonstration_start_url_accepts_the_application():
    assert start_url_for("http://127.0.0.1:8000", ["127.0.0.1"], "/demo/crm") == "http://127.0.0.1:8000/demo/crm"
    assert not host_allowed("file://127.0.0.1/etc/passwd", ["127.0.0.1"])


@pytest.mark.parametrize(("text", "secret"), [
    ("password: hunter2 please", "hunter2"),
    ("api_key=abc123def", "abc123def"),
    ("https://x.test/?token=zzz999&page=2", "zzz999"),
    ("token=ghp_abcdefghijklmnopqrstuvwx", "ghp_abcdefghij"),
    ("use moss_sk_0123456789abcdef now", "0123456789abcdef"),
    ("Authorization: Bearer proj_12345678:moss_secretpart99", "secretpart99"),
    ("card 4111 1111 1111 1111 ok", "4111 1111"),
])
def test_redaction_free_text_secrets(text, secret):
    assert secret not in redact_text(text)


def test_redaction_keeps_dates_and_names():
    for text in ("2026-09-14 123456789012", "source moss_router chose it", "reset the password for Mei Chen"):
        assert redact_text(text) == text


def _numeric_skill(*names: str) -> Skill:
    step = Step(id="open", action=Action.NAVIGATE, value="/x", evidence=["e"])
    return Skill(id="n-one", name="Numbers", inputs=[InputSpec(name=n, type="number") for n in names], execution=Execution(steps=[step]))


def test_a_date_is_not_read_as_an_amount():
    assert resolve(_numeric_skill("amount"), "receipt dated 2026-09-14 for 38.50").values == {"amount": 38.5}


def test_one_number_cannot_fill_two_inputs():
    two = _numeric_skill("quantity", "unit_price")
    assert resolve(two, "3 units at 20 each").values == {"quantity": 3.0, "unit_price": 20.0}
    assert resolve(two, "order 3 units").missing == ["unit_price"]


def test_csv_decimal_comma_goes_to_a_person(tmp_path):
    (tmp_path / "a.csv").write_text('merchant,date,amount,category\nCafe,2026-09-14,"12,50",Meals\nAir,2026-09-14,"1,250.00",Travel\n', encoding="utf-8")
    bad, good = items_from_folder(tmp_path, None)
    assert bad.review and "12,50" in bad.review[0]
    assert good.inputs["amount"] == "1250.00"


@pytest.mark.asyncio
async def test_any_mode_needs_a_declared_check_to_pass():
    skill = _numeric_skill()
    skill.expected_outputs = [OutputSpec(name="status")]
    skill.verification = Verification(mode="any", checks=[Check(id="c", kind="output_equals", params={"name": "status", "equals": "Resolved"})])
    task = ProviderTask(id="t", provider="playwright", status=ProviderStatus.SUCCEEDED, outputs={"status": "Pending"})
    report = await Verifier(None).verify(skill, task, {}, base_url="http://127.0.0.1", allowed_hosts=["127.0.0.1"])
    assert "c" in report.failed_checks and report.status != VerificationStatus.VERIFIED


@pytest.mark.asyncio
async def test_semantic_quote_cannot_be_our_own_header():
    class QuotesHeader:
        capabilities = InferenceCapabilities(generative=True, json_mode=True, reports_cost=False)

        async def complete(self, system, prompt, *, json_schema=None):
            return InferenceResult(text='{"holds": true, "evidence_quote": "PAGE TEXT:"}', usage=Usage(), provider="x")

    check = Check(id="s", kind="semantic", params={"claim": "done"})
    task = ProviderTask(id="t", provider="playwright", status=ProviderStatus.SUCCEEDED)
    result = await Verifier(None, inference=QuotesHeader())._semantic(check, check.params, task, Evidence(body_text=""))
    assert result.passed is None


def test_router_does_not_accept_part_of_a_date_as_a_stated_number():
    spec = InputSpec(name="amount", type="number")
    request = "receipt dated 2026-09-14 for 38.50"
    assert _stated(spec, 2026, request, date(2026, 11, 28))[0] is False
    assert _stated(spec, 38.5, request, date(2026, 11, 28)) == (True, 38.5)
