"""Request context: DB session, authentication, authorization, rate limiting. Everything is workspace-scoped."""
from __future__ import annotations

import hashlib
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any

from fastapi import Depends, Header, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from apppilot.core.config import Settings
from apppilot.core.errors import Forbidden, TooManyRequests, Unauthorized
from apppilot.core.util import utcnow
from apppilot.db import models as m
from apppilot.execution.interfaces import ExecutionProvider
from apppilot.observation.browser import BrowserRuntime
from apppilot.orchestrator.service import Orchestrator
from apppilot.security.secrets import SecretBox
from apppilot.verification.engine import Verifier


@dataclass(frozen=True)
class Ctx:
    ws: str
    user: str
    role: str

    def require_admin(self) -> None:
        if self.role != "admin":
            raise Forbidden("this action needs an administrator")


class RateLimiter:
    def __init__(self, per_minute: int) -> None:
        self.per_minute, self.hits = per_minute, defaultdict(deque)  # type: ignore[var-annotated]

    def check(self, key: str) -> None:
        if self.per_minute <= 0:
            return
        now, q = time.monotonic(), self.hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_minute:
            raise TooManyRequests(f"rate limit of {self.per_minute}/minute exceeded", details={"retry_after_s": int(60 - (now - q[0])) + 1})
        q.append(now)


@dataclass
class Services:
    settings: Settings
    engine: AsyncEngine
    sm: async_sessionmaker[AsyncSession]
    runtime: BrowserRuntime
    provider: ExecutionProvider
    verifier: Verifier
    orchestrator: Orchestrator
    secrets: SecretBox
    limiter: RateLimiter
    local_ctx: Ctx | None = None
    moss_inference: Any = None  # MossInferenceProvider when enabled + configured (never the default)
    moss_tasks: Any = None  # MossTasksProvider when enabled + configured; goal tasks only
    recordings: dict[str, Any] = field(default_factory=dict)  # live demonstration recorders


def svc(request: Request) -> Services:
    s: Services = request.app.state.svc
    return s


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """Handlers commit explicitly (`await db.commit()`) so a response is never sent before its writes are durable."""
    async with svc(request).sm() as db:
        try:
            yield db
        except Exception:
            await db.rollback()
            raise


async def get_ctx(request: Request, db: AsyncSession = Depends(get_db), authorization: str | None = Header(default=None)) -> Ctx:
    s = svc(request)
    if s.settings.auth_mode == "local":
        assert s.local_ctx is not None
        return s.local_ctx
    if not authorization or not authorization.lower().startswith("bearer "):
        raise Unauthorized("missing bearer token")
    digest = hashlib.sha256(authorization[7:].strip().encode()).hexdigest()
    found = (await db.execute(select(m.User, m.ApiToken).join(m.ApiToken, m.ApiToken.user_id == m.User.id).where(m.ApiToken.token_hash == digest))).first()
    if not found:
        raise Unauthorized("invalid token")
    row, tok = found
    exp = tok.expires_at.replace(tzinfo=UTC) if tok.expires_at and tok.expires_at.tzinfo is None else tok.expires_at
    if tok.revoked_at or (exp and exp <= utcnow()):
        raise Unauthorized("token revoked or expired")
    return Ctx(ws=row.workspace_id, user=row.id, role=row.role)


def page(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> tuple[int, int]:
    return limit, offset


def iso(dt: Any) -> str | None:
    # SQLite returns naive datetimes. They are stored as UTC, so say so, or browsers read them as local time.
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat() if dt else None
