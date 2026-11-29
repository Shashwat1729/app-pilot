from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.api.deps import Ctx, get_ctx, get_db, iso, page, svc
from apppilot.api.serializers import approval_out, execution_out, task_out
from apppilot.core.redaction import redact_deep
from apppilot.db import models as m
from apppilot.orchestrator.states import TERMINAL, TaskState
from apppilot.skills.matching import rank
from apppilot.skills.service import SkillService

router = APIRouter(tags=["tasks"])
PAUSED = {TaskState.WAITING_FOR_INPUT, TaskState.WAITING_FOR_APPROVAL, TaskState.NEEDS_INTERVENTION}


class TaskIn(BaseModel):
    request: str = Field(min_length=3, max_length=4000)
    application: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    max_runtime_s: int | None = Field(default=None, ge=5, le=1800)


class InputIn(BaseModel):
    values: dict[str, Any]


class InterventionIn(BaseModel):
    outcome: str = Field(pattern="^(confirm|fail|retry)$")
    note: str = ""
    acknowledge_irreversible: bool = False


class MatchIn(BaseModel):
    request: str
    application: str | None = None


@router.post("/tasks", status_code=201)
async def create_task(body: TaskIn, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db),
                      idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict[str, Any]:
    s = svc(request)
    s.limiter.check(ctx.user)
    budget = {"max_runtime_s": body.max_runtime_s} if body.max_runtime_s else {}
    tid = await s.orchestrator.submit(ctx.ws, ctx.user, body.request, application=body.application, inputs=body.inputs,
                                      idempotency_key=idempotency_key, budget=budget)
    t = await s.orchestrator.get_task(db, ctx.ws, tid)
    return task_out(t)


@router.get("/tasks")
async def list_tasks(state: str | None = None, pg: tuple[int, int] = Depends(page), ctx: Ctx = Depends(get_ctx),
                     db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    q = select(m.Task).where(m.Task.workspace_id == ctx.ws)
    if state:
        q = q.where(m.Task.state == state)
    total = (await db.execute(select(func.count()).select_from(q.subquery()))).scalar_one()
    rows = (await db.execute(q.order_by(m.Task.created_at.desc()).limit(pg[0]).offset(pg[1]))).scalars().all()
    return {"total": total, "items": [task_out(t) for t in rows]}


@router.post("/tasks/match")
async def preview_match(body: MatchIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cands = await SkillService(db, ctx.ws, ctx.user).candidates()
    return {"results": [r.to_dict() for r in rank(body.request, cands, application=body.application)[:8]]}


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    t = await svc(request).orchestrator.get_task(db, ctx.ws, task_id)
    execs = (await db.execute(select(m.Execution).where(m.Execution.task_id == task_id).order_by(m.Execution.attempt))).scalars().all()
    ver = (await db.execute(select(m.VerificationResult).where(m.VerificationResult.task_id == task_id).order_by(m.VerificationResult.created_at.desc()))).scalars().first()
    aps = (await db.execute(select(m.Approval).where(m.Approval.subject_id == task_id))).scalars().all()
    return {**task_out(t), "executions": [execution_out(e) for e in execs], "verification": ver.report if ver else None,
            "approvals": [approval_out(a) for a in aps]}


@router.get("/tasks/{task_id}/events")
async def task_events(task_id: str, request: Request, after: int = 0, ctx: Ctx = Depends(get_ctx),
                      db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await svc(request).orchestrator.get_task(db, ctx.ws, task_id)
    rows = (await db.execute(select(m.ExecutionEvent).where(m.ExecutionEvent.task_id == task_id, m.ExecutionEvent.seq > after).order_by(m.ExecutionEvent.seq))).scalars().all()
    return {"items": [{"seq": e.seq, "ts": iso(e.ts), "type": e.type, "data": redact_deep(e.data)} for e in rows]}


@router.get("/tasks/{task_id}/stream")
async def stream(task_id: str, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db),
                 last_event_id: str | None = Header(default=None, alias="Last-Event-ID")) -> StreamingResponse:
    s = svc(request)
    await s.orchestrator.get_task(db, ctx.ws, task_id)

    async def gen() -> AsyncIterator[str]:
        last = int(last_event_id) if last_event_id and last_event_id.isdigit() else 0
        idle = 0
        while True:
            if await request.is_disconnected():
                return
            async with s.sm() as d2:
                rows = (await d2.execute(select(m.ExecutionEvent).where(m.ExecutionEvent.task_id == task_id, m.ExecutionEvent.seq > last).order_by(m.ExecutionEvent.seq))).scalars().all()
                state = (await d2.execute(select(m.Task.state).where(m.Task.id == task_id))).scalar_one()
            for e in rows:
                last = e.seq
                yield f"id: {e.seq}\nevent: {e.type}\ndata: {json.dumps({'seq': e.seq, 'ts': iso(e.ts), **redact_deep(e.data)})}\n\n"
            if not rows and TaskState(state) in TERMINAL | PAUSED:
                yield f"event: end\ndata: {json.dumps({'state': state})}\n\n"
                return
            idle = 0 if rows else idle + 1
            if idle and idle % 40 == 0:
                yield ": keepalive\n\n"
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/tasks/{task_id}/input")
async def provide_input(task_id: str, body: InputIn, request: Request, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    t = await svc(request).orchestrator.provide_input(ctx.ws, ctx.user, task_id, body.values)
    return task_out(t)


@router.post("/tasks/{task_id}/cancel")
async def cancel(task_id: str, request: Request, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    return task_out(await svc(request).orchestrator.cancel(ctx.ws, ctx.user, task_id))


@router.post("/tasks/{task_id}/intervention")
async def intervene(task_id: str, body: InterventionIn, request: Request, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    if body.outcome == "retry" and body.acknowledge_irreversible:
        ctx.require_admin()  # accepting that an irreversible step may run twice is a reviewer decision
    t = await svc(request).orchestrator.resolve_intervention(ctx.ws, ctx.user, task_id, outcome=body.outcome, note=body.note,
                                                              acknowledge_irreversible=body.acknowledge_irreversible)
    return task_out(t)


class DecisionIn(BaseModel):
    approve: bool
    note: str = ""


@router.get("/approvals")
async def list_approvals(status: str | None = None, pg: tuple[int, int] = Depends(page), ctx: Ctx = Depends(get_ctx),
                         db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    q = select(m.Approval).where(m.Approval.workspace_id == ctx.ws)
    if status:
        q = q.where(m.Approval.status == status)
    rows = (await db.execute(q.order_by(m.Approval.created_at.desc()).limit(pg[0]).offset(pg[1]))).scalars().all()
    return {"items": [approval_out(a) for a in rows]}


@router.post("/approvals/{approval_id}/decision")
async def decide(approval_id: str, body: DecisionIn, request: Request, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    ctx.require_admin()  # approving a HIGH-risk plan is a reviewer decision
    return approval_out(await svc(request).orchestrator.decide_approval(ctx.ws, ctx.user, approval_id, body.approve, body.note))
