from __future__ import annotations

import hashlib
import secrets as pysecrets
from collections import defaultdict
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.api.deps import Ctx, get_ctx, get_db, iso, page, svc
from apppilot.core.errors import Conflict, NotFound, ValidationFailed
from apppilot.core.redaction import redact_deep
from apppilot.core.util import utcnow
from apppilot.db import models as m
from apppilot.db.audit import audit, verify_chain
from apppilot.db.usage import MODEL_KINDS, model_spend_usd
from apppilot.learning.failures import cluster, summarize

router = APIRouter()
health = APIRouter(tags=["health"])


@health.get("/health")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@health.get("/health/ready")
async def ready(request: Request) -> dict[str, Any]:
    s = svc(request)
    async with s.sm() as db:
        await db.execute(text("SELECT 1"))
    return {"status": "ready", "database": "ok", "auth_mode": s.settings.auth_mode, "execution_provider": s.provider.name,
            "demo_apps": s.settings.demo_apps_enabled}


# ---- providers & settings -----------------------------------------------------------------------
@router.get("/providers", tags=["providers"])
async def providers(request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    s = svc(request)
    cap = s.provider.capabilities.model_dump()
    return {"items": [
        {"name": "playwright", "kind": "execution", "status": "available", "default": True, "capabilities": cap,
         "note": "Local Chromium. Runs recorded skills deterministically; no credentials needed."},
        {"name": "mock", "kind": "execution", "status": "available", "default": False, "capabilities": {"is_mock": True},
         "note": "Test double. Output is always flagged mock and can never be verified."},
        {"name": "moss", "kind": "retrieval", "status": "configured" if s.orchestrator.external_memory else "not_configured", "default": False,
         "enabled": bool(s.orchestrator.external_memory),
         "note": "Moss retrieval (query-only, advisory memory; set MOSS_RETRIEVAL_ENABLED). Needs the Moss SDK, which did not load natively on the Windows test machine."},
        {"name": "moss", "kind": "inference", "status": "configured" if s.moss_inference else "not_configured", "default": False,
         "note": "Moss Responses API (set MOSS_INFERENCE_ENABLED; a skill with a semantic check then sends redacted page text, outputs and the claim to Moss). Live runs are in experiments/moss/."},
        {"name": "moss", "kind": "skill-routing", "status": "configured" if s.orchestrator.router else "not_configured", "default": False,
         "note": "Moss Inference function tools choose the saved skill and read its inputs (set MOSS_ROUTING_ENABLED; sends the redacted request text, skill names and descriptions, non-sensitive input definitions and the date to Moss). Falls back to local matching on any Moss error."},
        {"name": "moss", "kind": "execution-goal", "status": "configured" if s.moss_tasks else "not_configured", "default": False,
         "capabilities": {"supports_goal_tasks": True, "supports_skill_runs": False, "reports_cost": True},
         "note": "Moss Tasks: autonomous cloud-browser agent for goals on PUBLIC urls only. No per-step approval, so never used for skill replay. Not yet part of the task flow. Live runs are in experiments/moss/."},
        {"name": "local", "kind": "inference", "status": "available", "default": True,
         "note": "Deterministic rule-based matching; generative inference is optional and not configured."},
    ]}


class ProviderIn(BaseModel):
    enabled: bool = True
    settings: dict[str, Any] = Field(default_factory=dict)
    secret: dict[str, str] | None = None  # e.g. {"api_key": "..."} — encrypted at rest, never returned


@router.put("/providers/{name}/config", tags=["providers"])
async def put_provider(name: str, body: ProviderIn, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()
    if name not in {"playwright", "mock", "moss", "local"}:
        raise NotFound(f"unknown provider '{name}'")
    row = (await db.execute(select(m.ProviderConfig).where(m.ProviderConfig.workspace_id == ctx.ws, m.ProviderConfig.name == name))).scalar_one_or_none()
    if row is None:
        row = m.ProviderConfig(workspace_id=ctx.ws, name=name, kind="execution")
        db.add(row)
    row.enabled, row.settings = body.enabled, redact_deep(body.settings)
    if body.secret:
        row.secret_ref = svc(request).secrets.seal(body.secret)
    await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="provider.configure", subject=name, detail={"enabled": body.enabled, "secret_set": bool(body.secret)})
    await db.commit()
    return {"name": name, "enabled": row.enabled, "settings": row.settings, "secret_configured": bool(row.secret_ref)}


@router.get("/settings", tags=["settings"])
async def get_settings_(request: Request, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    st = svc(request).settings
    return {"app_env": st.app_env, "auth_mode": st.auth_mode, "browser_headless": st.browser_headless, "step_timeout_ms": st.step_timeout_ms,
            "task_timeout_s": st.task_timeout_s, "rate_limit_per_minute": st.rate_limit_per_minute, "demo_apps_enabled": st.demo_apps_enabled,
            "moss_configured": bool(st.moss_project_id and st.moss_project_key), "role": ctx.role}


class TokenIn(BaseModel):
    label: str = Field(default="", max_length=80)
    role: str = Field(default="member", pattern="^(admin|member)$")
    name: str = Field(min_length=1, max_length=120)
    expires_in_days: int | None = Field(default=90, ge=1, le=3650)  # null = never expires


@router.post("/tokens", status_code=201, tags=["settings"])
async def create_token(body: TokenIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Creates a user in the caller's workspace and returns the bearer token ONCE (only its hash is stored)."""
    ctx.require_admin()
    u = m.User(workspace_id=ctx.ws, name=body.name, role=body.role)
    db.add(u)
    await db.flush()
    token = "ap_" + pysecrets.token_urlsafe(32)
    db.add(m.ApiToken(user_id=u.id, token_hash=hashlib.sha256(token.encode()).hexdigest(), label=body.label,
                      expires_at=utcnow() + timedelta(days=body.expires_in_days) if body.expires_in_days else None))
    await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="token.create", subject=u.id, detail={"role": body.role})
    await db.commit()
    return {"user_id": u.id, "token": token, "note": "Store this now; it cannot be shown again."}


@router.delete("/tokens/{user_id}", tags=["settings"])
async def revoke_tokens(user_id: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Revokes every token of a user in the caller's workspace (immediately; the user row is kept for history)."""
    ctx.require_admin()
    if user_id == ctx.user:
        raise Conflict("you cannot revoke your own tokens (that could leave the workspace without an administrator)")
    u = (await db.execute(select(m.User).where(m.User.id == user_id, m.User.workspace_id == ctx.ws))).scalar_one_or_none()
    if not u:
        raise NotFound("user not found")
    toks = (await db.execute(select(m.ApiToken).where(m.ApiToken.user_id == user_id, m.ApiToken.revoked_at.is_(None)))).scalars().all()
    for t in toks:
        t.revoked_at = utcnow()
    await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="token.revoke", subject=user_id, detail={"count": len(toks)})
    await db.commit()
    return {"revoked": len(toks)}


# ---- analytics ----------------------------------------------------------------------------------
@router.get("/analytics/summary", tags=["analytics"])
async def analytics(ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    tasks = (await db.execute(select(m.Task).where(m.Task.workspace_id == ctx.ws))).scalars().all()
    by_state: dict[str, int] = defaultdict(int)
    for t in tasks:
        by_state[t.state] += 1
    done = by_state.get("COMPLETED", 0)
    finished = sum(by_state.get(k, 0) for k in ("COMPLETED", "FAILED", "VERIFICATION_FAILED", "TIMED_OUT"))
    verified = sum(1 for t in tasks if t.report.get("verified"))
    durations: list[int] = [int(d) for t in tasks if (d := t.report.get("duration_ms"))]
    skills = (await db.execute(select(m.Skill).where(m.Skill.workspace_id == ctx.ws))).scalars().all()
    table = []
    for sk in skills:
        vs = (await db.execute(select(m.SkillVersion).where(m.SkillVersion.skill_id == sk.id))).scalars().all()
        runs, ver = sum(v.runs for v in vs), sum(v.verified_successes for v in vs)
        table.append({"slug": sk.slug, "name": sk.name, "runs": runs, "verified": ver, "verified_rate": round(ver / runs, 3) if runs else None,
                      "avg_duration_ms": int(sum(v.total_duration_ms for v in vs) / runs) if runs else None})
    fails = (await db.execute(select(m.FailureRecord).where(m.FailureRecord.workspace_id == ctx.ws))).scalars().all()
    cost = (await db.execute(select(func.sum(m.UsageRecord.cost_usd)).where(m.UsageRecord.workspace_id == ctx.ws, m.UsageRecord.kind == "execution"))).scalar_one()
    model_calls = (await db.execute(select(func.count()).select_from(m.UsageRecord).where(m.UsageRecord.workspace_id == ctx.ws, m.UsageRecord.kind.in_(MODEL_KINDS)))).scalar_one()
    return {"tasks_total": len(tasks), "by_state": dict(by_state), "completed": done,
            "verified_success_rate": round(verified / finished, 3) if finished else None,
            "avg_duration_ms": int(sum(durations) / len(durations)) if durations else None, "skills": sorted(table, key=lambda r: -r["runs"]),
            "failures_by_class": summarize(fails), "provider_reported_cost_usd": cost,
            "model_calls_recorded": model_calls, "estimated_model_cost_usd": await model_spend_usd(db, ctx.ws),  # our price table, not a bill
            "cost_note": "Only provider-reported costs are summed; local Playwright runs report none." if cost is None else None,
            "pending_approvals": (await db.execute(select(func.count()).select_from(m.Approval).where(m.Approval.workspace_id == ctx.ws, m.Approval.status == "PENDING"))).scalar_one()}


@router.get("/failures", tags=["analytics"])
async def failures(pg: tuple[int, int] = Depends(page), ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = (await db.execute(select(m.FailureRecord).where(m.FailureRecord.workspace_id == ctx.ws).order_by(m.FailureRecord.created_at.desc()).limit(pg[0]).offset(pg[1]))).scalars().all()
    allrows = (await db.execute(select(m.FailureRecord).where(m.FailureRecord.workspace_id == ctx.ws))).scalars().all()
    return {"items": [{"id": f.id, "task_id": f.task_id, "skill": f.skill_slug, "version": f.skill_version, "failed_step": f.failed_step,
                       "classification": f.classification, "error": f.error, "final_outcome": f.final_outcome, "created_at": iso(f.created_at)} for f in rows],
            "clusters": [c.to_dict() for c in cluster(allrows)]}


# ---- memory -------------------------------------------------------------------------------------
class MemoryIn(BaseModel):
    layer: str = Field(pattern="^(user|application|skill|history|community)$")
    scope_key: str = Field(default="", max_length=80)
    content: str = Field(min_length=1, max_length=2000)


@router.get("/memory", tags=["memory"])
async def list_memory(layer: str | None = None, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    q = select(m.Memory).where(m.Memory.workspace_id == ctx.ws)
    if layer:
        q = q.where(m.Memory.layer == layer)
    rows = (await db.execute(q.order_by(m.Memory.created_at.desc()))).scalars().all()
    return {"items": [{"id": r.id, "layer": r.layer, "scope_key": r.scope_key, "content": r.content, "created_at": iso(r.created_at)} for r in rows]}


@router.post("/memory", status_code=201, tags=["memory"])
async def add_memory(body: MemoryIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    from apppilot.security.injection import scan_untrusted
    if scan_untrusted(body.content):
        raise ValidationFailed("memory content looks like an instruction-injection attempt and was not stored")
    row = m.Memory(workspace_id=ctx.ws, user_id=ctx.user, layer=body.layer, scope_key=body.scope_key, content=body.content)
    db.add(row)
    await db.commit()
    return {"id": row.id}


@router.delete("/memory/{mem_id}", status_code=204, tags=["memory"])
async def del_memory(mem_id: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> Response:
    row = (await db.execute(select(m.Memory).where(m.Memory.id == mem_id, m.Memory.workspace_id == ctx.ws))).scalar_one_or_none()
    if not row:
        raise NotFound("memory not found")
    await db.delete(row)
    await db.commit()
    return Response(status_code=204)


@router.get("/memory/recall", tags=["memory"])
async def recall_memory(request_text: str, application: str | None = None, skill: str | None = None, ctx: Ctx = Depends(get_ctx),
                        db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    from apppilot.memory.retrieval import recall
    return {"items": [r.to_dict() for r in await recall(db, ctx.ws, request_text, application=application, skill=skill)],
            "note": "Advisory only: memory never selects actions or fills inputs."}


# ---- improvement proposals ----------------------------------------------------------------------
@router.post("/improvements/generate", tags=["analytics"], status_code=201)
async def generate_improvements(min_count: int = 2, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    from apppilot.learning.improvement import ImprovementService
    made = await ImprovementService(db, ctx.ws, ctx.user).generate(min_count=max(1, min_count))
    await db.commit()
    return {"created": made}


@router.get("/improvements", tags=["analytics"])
async def list_improvements(ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = (await db.execute(select(m.Approval).where(m.Approval.workspace_id == ctx.ws, m.Approval.kind == "improvement_proposal")
                             .order_by(m.Approval.created_at.desc()).limit(50))).scalars().all()
    return {"items": [{"id": a.id, "status": a.status, "summary": a.summary, **a.details} for a in rows]}


# ---- audit --------------------------------------------------------------------------------------
@router.get("/audit", tags=["audit"])
async def audit_log(pg: tuple[int, int] = Depends(page), ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()
    rows = (await db.execute(select(m.AuditLog).where(m.AuditLog.workspace_id == ctx.ws).order_by(m.AuditLog.id.desc()).limit(pg[0]).offset(pg[1]))).scalars().all()
    return {"chain_valid": await verify_chain(db, ctx.ws),
            "items": [{"id": r.id, "ts": iso(r.ts), "actor": r.actor, "action": r.action, "subject": r.subject, "detail": r.detail} for r in rows]}
