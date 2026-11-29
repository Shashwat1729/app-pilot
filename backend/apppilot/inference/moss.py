"""Moss Inference adapter (POST /v1/responses). Implements InferenceProvider.

Written from the public API reference and exercised live (see experiments/moss/). Sends only documented fields
(`model`, `instructions`, `input`, `text`, `max_output_tokens`). Output is read from the OpenAI-shaped `output` items.

Retry safety: Moss documents `Idempotency-Key` for `/v1/tasks` only, not for this route, so none is sent. The client
therefore does not re-send this POST after a timeout or 5xx (it may already have been billed).
"""
from __future__ import annotations

import json
from typing import Any

import jsonschema

from apppilot.core.errors import ProviderUnavailable, ValidationFailed
from apppilot.inference.interfaces import InferenceCapabilities, InferenceResult, Usage, billed
from apppilot.inference.moss_prices import estimate_cost
from apppilot.providers.moss_http import MossApiError, MossHttp, map_moss_error

DEFAULT_MODEL = "moss/fastlane-1"


def extract_text(body: dict[str, Any]) -> str:
    parts: list[str] = []
    for item in body.get("output") or []:
        if isinstance(item, dict) and item.get("type", "message") == "message":
            for c in item.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "output_text":
                    parts.append(str(c.get("text", "")))
    return "".join(parts)


class MossInferenceProvider:
    name = "moss"
    capabilities = InferenceCapabilities(generative=True, json_mode=True, reports_cost=True)

    def __init__(self, http: MossHttp, *, model: str = DEFAULT_MODEL, max_output_tokens: int = 1024, reply_cache: bool = True) -> None:
        self.http, self.model, self.max_output_tokens = http, model, max_output_tokens
        # Moss answers a repeated request from its reply cache, with no model call. Turn that off to take repeated measurements.
        self.headers = {} if reply_cache else {"X-Moss-Cache": "off"}

    async def complete(self, system: str, prompt: str, *, json_schema: dict[str, Any] | None = None) -> InferenceResult:
        body: dict[str, Any] = {"model": self.model, "instructions": system, "input": prompt, "max_output_tokens": self.max_output_tokens}
        if json_schema:
            body["text"] = {"format": {"type": "json_schema", "name": "result", "schema": json_schema}}
        try:
            r = await self.http.request("POST", "/responses", json=body, headers=self.headers)
        except MossApiError as e:
            raise map_moss_error(e) from e
        try:
            data = r.json()
            if not isinstance(data, dict):
                raise TypeError("reply is not a JSON object")
            if data.get("status") == "incomplete":
                cut = ProviderUnavailable(f"Moss reply was cut short ({(data.get('incomplete_details') or {}).get('reason')}); billed usage={data.get('usage')}")
                raise billed(cut, provider=self.name, model=self.model, usage=data.get("usage"), cost_usd=estimate_cost(self.model, data.get("usage") or {}))
            text = extract_text(data)
            u = data.get("usage") or {}
            tin, tout = u.get("input_tokens"), u.get("output_tokens")
            cost = estimate_cost(self.model, u)
        except (ValueError, TypeError, AttributeError, KeyError) as e:  # not JSON, or not the documented shape
            raise ProviderUnavailable(f"Moss inference reply could not be read ({type(e).__name__})") from e
        if json_schema:
            try:
                jsonschema.validate(json.loads(text), json_schema)  # never trust the model to honour the schema
            except (ValueError, jsonschema.ValidationError, jsonschema.SchemaError) as e:
                raise billed(ValidationFailed("Moss reply did not match the requested JSON schema"), provider=self.name, model=self.model,
                             usage=u, cost_usd=cost) from e
        return InferenceResult(text=text, usage=Usage(input_tokens=tin, output_tokens=tout, cost_usd=cost), provider=self.name)
