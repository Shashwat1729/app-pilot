"""Inference provider abstraction (model-independent). Moss/OpenAI/etc. adapters implement this."""
from __future__ import annotations

import json
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from apppilot.core.errors import ProviderUnavailable


class Usage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None  # only if the provider reports it


class InferenceResult(BaseModel):
    text: str
    usage: Usage = Field(default_factory=Usage)
    provider: str = ""


def billed(error: Exception, *, provider: str, model: str, usage: Any, cost_usd: float | None) -> Exception:
    """Attach the reported token usage to the error raised for an unusable reply, so the caller can still record the spend."""
    if isinstance(usage, dict) and (usage.get("input_tokens") is not None or usage.get("output_tokens") is not None):
        setattr(error, "model_call", {"provider": provider, "model": model, "input_tokens": usage.get("input_tokens"),  # noqa: B010
                                      "output_tokens": usage.get("output_tokens"), "cost_usd": cost_usd})
    return error


class InferenceCapabilities(BaseModel):
    generative: bool = False
    json_mode: bool = False
    embeddings: bool = False
    reports_cost: bool = False


@runtime_checkable
class InferenceProvider(Protocol):
    name: str
    capabilities: InferenceCapabilities

    async def complete(self, system: str, prompt: str, *, json_schema: dict[str, Any] | None = None) -> InferenceResult: ...


class LocalInferenceProvider:
    """Default provider: no model. Everything rule-based in AppPilot works without it; callers must
    check `capabilities.generative` and degrade (e.g. semantic checks become 'inconclusive')."""

    name = "local"
    capabilities = InferenceCapabilities(generative=False)

    async def complete(self, system: str, prompt: str, *, json_schema: dict[str, Any] | None = None) -> InferenceResult:
        raise ProviderUnavailable("no generative inference provider configured")


class ScriptedInferenceProvider:
    """Deterministic test double. Never registered outside tests."""

    name = "scripted"
    capabilities = InferenceCapabilities(generative=True, json_mode=True)

    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    async def complete(self, system: str, prompt: str, *, json_schema: dict[str, Any] | None = None) -> InferenceResult:
        self.prompts.append(prompt)
        r = self.replies.pop(0) if self.replies else {}
        return InferenceResult(text=r if isinstance(r, str) else json.dumps(r), provider=self.name)
