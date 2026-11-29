"""Estimated Moss spend, kept in usage_records, and the optional soft spending cap."""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.db import models as m

MODEL_KINDS = ("routing", "verification")  # model calls priced by our own estimate; "execution" rows carry provider-reported costs


async def model_spend_usd(db: AsyncSession, ws: str) -> float:
    q = select(func.sum(m.UsageRecord.cost_usd)).where(m.UsageRecord.workspace_id == ws, m.UsageRecord.kind.in_(MODEL_KINDS))
    return float((await db.execute(q)).scalar_one() or 0.0)


async def over_budget(db: AsyncSession, ws: str, budget_usd: float | None) -> bool:
    """A soft cap: calls already in flight can overshoot it, and a call whose model has no listed price adds nothing."""
    return budget_usd is not None and await model_spend_usd(db, ws) >= budget_usd


def model_usage(ws: str, task_id: str | None, kind: str, call: dict[str, Any]) -> m.UsageRecord:
    return m.UsageRecord(workspace_id=ws, task_id=task_id, provider=str(call.get("provider") or "moss")[:40], kind=kind,
                         units={k: call.get(k) for k in ("model", "input_tokens", "output_tokens")}, cost_usd=call.get("cost_usd"))
