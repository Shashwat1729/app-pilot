"""Application adapters: optional hooks that supply *ground truth* and sample inputs.

For the bundled demo applications the oracle is the app's own JSON state endpoint. For arbitrary
applications no adapter exists, and test inputs must be supplied by the user — AppPilot never invents
records it cannot observe.
"""
from __future__ import annotations

from typing import Any, Protocol

import httpx

from apppilot.skills.spec import Skill


class ApplicationAdapter(Protocol):
    async def unseen_inputs(self, skill: Skill, base_url: str, exclude: dict[str, Any], n: int) -> list[dict[str, Any]]: ...
    async def reset(self, base_url: str) -> bool: ...
    async def ground_truth(self, skill: Skill, base_url: str, inputs: dict[str, Any]) -> dict[str, Any]: ...


class OracleAdapter:
    """profile['oracle'] = {records_url, entity_field, output_fields:{substring: field}}"""

    def __init__(self, cfg: dict[str, Any], client: httpx.AsyncClient | None = None) -> None:
        self.cfg, self.client = cfg, client

    async def reset(self, base_url: str) -> bool:
        """Restore the sandbox to its seed state (demo apps only). The recording itself mutated the app,
        so replaying the demonstration on the same record would otherwise double-apply its effects."""
        url = self.cfg.get("reset_url")
        if not url:
            return False
        c = self.client or httpx.AsyncClient(timeout=10)
        return (await c.post(base_url.rstrip("/") + url)).is_success

    async def _records(self, base_url: str) -> list[dict[str, Any]]:
        c = self.client or httpx.AsyncClient(timeout=10)
        r = await c.get(base_url.rstrip("/") + self.cfg["records_url"])
        r.raise_for_status()
        data: list[dict[str, Any]] = r.json()
        return data

    def _entity_param(self, skill: Skill, records: list[dict[str, Any]]) -> str | None:
        field = self.cfg["entity_field"]
        known = {str(r[field]).lower() for r in records}
        for i in skill.inputs:
            if i.derived_from_demo and i.derived_from_demo.lower() in known:
                return i.name
        return None

    async def unseen_inputs(self, skill: Skill, base_url: str, exclude: dict[str, Any], n: int) -> list[dict[str, Any]]:
        if self.cfg.get("reset_only"):  # a data-entry form has no pre-existing records to pick unseen inputs from: the caller supplies them
            return []
        records = await self._records(base_url)
        ent = self._entity_param(skill, records)
        if not ent:
            return []
        field = self.cfg["entity_field"]
        names = [str(r[field]) for r in records if str(r[field]).lower() != str(exclude.get(ent, "")).lower()]
        out: list[dict[str, Any]] = []
        for k, name in enumerate(names[:n]):
            row: dict[str, Any] = {}
            for i in skill.inputs:
                if i.name == ent:
                    row[i.name] = name
                elif i.type == "enum" and i.enum:
                    row[i.name] = i.enum[(i.enum.index(i.derived_from_demo) + 1 + k) % len(i.enum)] if i.derived_from_demo in i.enum else i.enum[k % len(i.enum)]
                elif i.type == "string":
                    row[i.name] = f"AppPilot validation note {k + 1}"
                else:
                    row[i.name] = i.default if i.default is not None else exclude.get(i.name)
            out.append(row)
        return out

    async def ground_truth(self, skill: Skill, base_url: str, inputs: dict[str, Any]) -> dict[str, Any]:
        records = await self._records(base_url)
        ent = self._entity_param(skill, records)
        if not ent:
            return {}
        rec = next((r for r in records if str(r[self.cfg["entity_field"]]).lower() == str(inputs.get(ent, "")).lower()), None)
        if not rec:
            return {}
        truth: dict[str, Any] = {}
        for o in skill.expected_outputs:
            for sub, fld in self.cfg.get("output_fields", {}).items():
                if sub in o.name and fld in rec:
                    truth[o.name] = rec[fld]
        return truth
