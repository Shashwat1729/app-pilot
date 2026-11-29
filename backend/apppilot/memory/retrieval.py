"""Memory retrieval (advisory only).

Layers: user (workspace-wide preferences), application (scope = app slug), skill (scope = skill id),
history (system-written outcome notes). Retrieved notes are shown to the human in the plan and attached to the
task for transparency. They are **never** used to choose actions, selectors or input values: skills stay
deterministic and evidence-linked (ADR-014). Content is injection-scanned on write and again on read.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.db import models as m
from apppilot.security.injection import scan_untrusted
from apppilot.skills.matching import tokens

LAYER_WEIGHT = {"skill": 1.0, "application": 0.8, "user": 0.6, "history": 0.5, "community": 0.2}
HISTORY_CAP = 50  # per skill, oldest pruned


@dataclass
class Recalled:
    id: str
    layer: str
    scope: str
    content: str
    score: float

    def to_dict(self) -> dict[str, object]:
        return self.__dict__.copy()


async def external_notes(provider: Any, request: str, limit: int | None = None) -> list[Recalled]:
    """Advisory notes from an external retrieval provider (e.g. Moss). Untrusted: injection-scanned, capped, never
    used to choose actions or values. Any provider failure yields no notes."""
    limit = limit or int(getattr(provider, "top_k", 3))
    try:
        docs = await provider.search(request, limit)
    except Exception:  # noqa: BLE001 - external enhancement must never block a task
        return []
    out: list[Recalled] = []
    for d in docs[:limit]:
        text = " ".join(str(d.text).split())[:500]
        if not text or scan_untrusted(text):
            continue
        out.append(Recalled(id=f"ext_{provider.name}_{len(out)}", layer="community", scope=provider.name, content=text, score=round(LAYER_WEIGHT["community"] * max(0.0, min(1.0, float(d.score))), 4)))
    return out


async def recall(db: AsyncSession, ws: str, request: str, *, application: str | None, skill: str | None, limit: int = 5) -> list[Recalled]:
    scopes = [s for s in (application, skill) if s]
    q = select(m.Memory).where(m.Memory.workspace_id == ws, or_(m.Memory.layer == "user", m.Memory.scope_key.in_(scopes or [""])))
    rows = (await db.execute(q.order_by(m.Memory.created_at.desc()).limit(300))).scalars().all()
    req = set(tokens(request))
    out: list[Recalled] = []
    for r in rows:
        if scan_untrusted(r.content):  # stored before a rule existed, or tampered with: never surface it
            continue
        overlap = len(req & set(tokens(r.content)))
        # Scope keys are only meaningful within their own layer: an application called "crm" must not unlock a skill-layer note scoped "crm".
        owner = {"application": application, "skill": skill, "history": skill}.get(r.layer)
        if r.layer != "user" and not (owner and r.scope_key == owner):
            continue
        if overlap == 0 and r.layer in {"user", "history"}:
            continue  # unrelated preferences/history are noise
        out.append(Recalled(r.id, r.layer, r.scope_key, r.content, round((overlap + 1) * LAYER_WEIGHT.get(r.layer, 0.3), 3)))
    return sorted(out, key=lambda x: -x.score)[:limit]


async def remember_outcome(db: AsyncSession, ws: str, skill: str, application: str | None, text: str) -> None:
    """History layer: a one-line factual outcome note (no user data beyond what the task already stored)."""
    db.add(m.Memory(workspace_id=ws, layer="history", scope_key=skill, content=text[:300], meta={"application": application}))
    await db.flush()
    rows = (await db.execute(select(m.Memory).where(m.Memory.workspace_id == ws, m.Memory.layer == "history", m.Memory.scope_key == skill)
                             .order_by(m.Memory.created_at.desc()).offset(HISTORY_CAP))).scalars().all()
    for r in rows:
        await db.delete(r)
