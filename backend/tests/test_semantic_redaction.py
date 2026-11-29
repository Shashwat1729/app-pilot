"""The semantic check can send page text to a remote model, so secret-looking text must not go with it."""
import json

import pytest

from apppilot.execution.interfaces import ProviderStatus, ProviderTask
from apppilot.inference.interfaces import InferenceCapabilities, InferenceResult, Usage
from apppilot.skills.spec import Check
from apppilot.verification.engine import Evidence, Verifier

SECRET = "sk-abcdefghijklmnopqrstuvwx"


class Capture:
    name = "capture"
    capabilities = InferenceCapabilities(generative=True, json_mode=True, reports_cost=False)

    def __init__(self) -> None:
        self.sent = ""

    async def complete(self, system, prompt, *, json_schema=None):
        self.sent = prompt
        return InferenceResult(text=json.dumps({"holds": True, "evidence_quote": "Enquiry marked resolved"}), usage=Usage(), provider=self.name)


@pytest.mark.asyncio
async def test_semantic_check_redacts_page_text_and_outputs_before_sending():
    model = Capture()
    task = ProviderTask(id="t", provider="playwright", status=ProviderStatus.SUCCEEDED, outputs={"note": f"token {SECRET}"})
    check = Check(id="s", kind="semantic", params={"claim": "the enquiry is resolved"})
    evidence = Evidence(body_text=f"Enquiry marked resolved. API key {SECRET}, card 4111111111111111")
    result = await Verifier(None, inference=model)._semantic(check, check.params, task, evidence)
    assert SECRET not in model.sent and "4111111111111111" not in model.sent
    assert result.passed is True
