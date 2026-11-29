"""Append-only, hash-chained audit log. Details are redacted before storage."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.core.redaction import redact_deep
from apppilot.core.util import canonical_json, sha256_hex, utcnow
from apppilot.db.models import AuditLog


async def audit(db: AsyncSession, *, workspace_id: str, actor: str, action: str, subject: str = "",
                detail: dict[str, Any] | None = None) -> AuditLog:
    det = redact_deep(detail or {})
    for attempt in range(8):  # a concurrent writer may take the same predecessor; the unique index rejects the fork, we re-link
        prev = (await db.execute(select(AuditLog.hash).where(AuditLog.workspace_id == workspace_id)
                                 .order_by(AuditLog.id.desc()).limit(1))).scalar_one_or_none() or ""
        ts = utcnow()
        h = sha256_hex(prev + canonical_json([workspace_id, actor, action, subject, det, ts.isoformat()]))
        row = AuditLog(ts=ts, workspace_id=workspace_id, actor=actor, action=action, subject=subject, detail=det,
                       prev_hash=prev, hash=h)
        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
            return row
        except SAIntegrityError:
            if attempt == 7:
                raise
    raise RuntimeError("unreachable")


async def verify_chain(db: AsyncSession, workspace_id: str) -> bool:
    rows = (await db.execute(select(AuditLog).where(AuditLog.workspace_id == workspace_id).order_by(AuditLog.id))).scalars().all()
    prev = ""
    for r in rows:
        exp = sha256_hex(prev + canonical_json([r.workspace_id, r.actor, r.action, r.subject, r.detail, r.ts.isoformat()]))
        # sqlite drops tz info on round-trip; compare with both forms
        exp2 = sha256_hex(prev + canonical_json([r.workspace_id, r.actor, r.action, r.subject, r.detail, r.ts.replace(tzinfo=__import__("datetime").UTC).isoformat()]))
        if r.prev_hash != prev or r.hash not in {exp, exp2}:
            return False
        prev = r.hash
    return True
