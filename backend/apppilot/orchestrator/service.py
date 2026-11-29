"""Orchestrator: request → skill selection → params → policy → approval → run → independent verification.

Rules enforced here:
* a task is COMPLETED only when verification says VERIFIED (or a human explicitly confirms);
* HIGH-risk/irreversible plans wait for a human approval recorded against the exact approval items;
* missing inputs are asked for, never guessed; no skill match is reported honestly (no invented plan);
* a restart never silently retries a run that might already have performed an irreversible action.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apppilot.core.errors import (
    Conflict,
    Forbidden,
    NotFound,
    ProviderUnavailable,
    ValidationFailed,
)
from apppilot.core.redaction import is_sensitive_key, redact_text
from apppilot.core.util import utcnow
from apppilot.db import models as m
from apppilot.db.audit import audit
from apppilot.db.usage import model_usage, over_budget
from apppilot.execution.interfaces import (
    ExecutionProvider,
    ProviderStatus,
    ProviderTask,
    TaskRequest,
)
from apppilot.inference.moss_router import MossSkillRouter, Route
from apppilot.learning.failures import classify
from apppilot.memory.retrieval import external_notes, recall, remember_outcome
from apppilot.orchestrator.states import TERMINAL, TaskState, check_transition
from apppilot.providers.interfaces import RetrievalProvider
from apppilot.security.injection import scan_untrusted
from apppilot.security.netguard import refuse_metadata_host
from apppilot.security.permissions import PolicyDecision, evaluate
from apppilot.security.secrets import SecretBox
from apppilot.skills.matching import (
    Candidate,
    EmbeddingProvider,
    MatchResult,
    rank,
    semantic_scores,
)
from apppilot.skills.params import resolve
from apppilot.skills.service import SkillService
from apppilot.skills.spec import Skill
from apppilot.verification.engine import VerificationStatus, Verifier

log = structlog.get_logger()
T = TaskState
MIN_MATCH_SCORE = 0.30


class Orchestrator:
    def __init__(self, sm: async_sessionmaker[AsyncSession], provider: ExecutionProvider, verifier: Verifier, *,
                 today: date | None = None, approval_policy: str = "high_only", default_timeout_s: int = 180,
                 poll_s: float = 0.25, headless: bool | None = None, embedder: EmbeddingProvider | None = None,
                 external_memory: RetrievalProvider | None = None, router: MossSkillRouter | None = None, trace_dir: Path | None = None,
                 secrets: SecretBox | None = None, max_steps: int = 200, moss_budget_usd: float | None = None) -> None:
        self.moss_budget_usd = moss_budget_usd  # soft cap on estimated routing and semantic-check spend
        self.max_steps = max_steps  # hard cap on executed steps per run (MAX_TASK_STEPS)
        self.secrets = secrets  # seals inputs a skill flags `sensitive` so they are never stored in plaintext
        self.trace_dir = trace_dir  # execution traces (already redacted at source) are saved here for learning and audit
        self.embedder = embedder
        self.external_memory = external_memory
        self.router = router
        self.sm, self.provider, self.verifier = sm, provider, verifier
        self.today, self.approval_policy, self.default_timeout_s = today, approval_policy, default_timeout_s
        self.poll_s, self.headless = poll_s, headless
        self._bg: dict[str, asyncio.Task[None]] = {}

    SEAL = "sealed:"

    def _seal(self, skill: Any, inputs: dict[str, Any], keep: set[str] | None = None) -> dict[str, Any]:
        if not self.secrets:
            return inputs
        names = {i.name for i in skill.inputs if i.sensitive} | (keep or set())  # once sealed, a name stays sealed across re-plans
        return {k: (self.SEAL + self.secrets.seal({"v": v}) if k in names and v not in (None, "") and not str(v).startswith(self.SEAL) else v)
                for k, v in inputs.items()}

    def _unseal(self, inputs: dict[str, Any]) -> dict[str, Any]:
        if not self.secrets:
            return dict(inputs)
        out: dict[str, Any] = {}
        for k, v in inputs.items():
            if isinstance(v, str) and v.startswith(self.SEAL):
                with contextlib.suppress(Exception):  # user text that merely starts with the marker is just text
                    v = self.secrets.open(v[len(self.SEAL):])["v"]
            out[k] = v
        return out

    # ---- plumbing ----------------------------------------------------------------------------
    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[AsyncSession]:
        async with self.sm() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def _event(self, db: AsyncSession, task_id: str, type_: str, data: dict[str, Any]) -> None:
        for _ in range(8):  # (task_id, seq) is unique: a concurrent writer that took our number makes us retry with the next one
            seq = (await db.execute(select(func.coalesce(func.max(m.ExecutionEvent.seq), 0)).where(m.ExecutionEvent.task_id == task_id))).scalar_one() + 1
            try:
                async with db.begin_nested():
                    db.add(m.ExecutionEvent(task_id=task_id, seq=seq, type=type_, data=data))
                    await db.flush()
                return
            except IntegrityError:
                continue
        raise Conflict("could not allocate an event sequence number")

    async def _to(self, db: AsyncSession, task: m.Task, new: TaskState, **data: Any) -> None:
        cur = TaskState(task.state)
        check_transition(cur, new)
        task.state = new.value
        await self._event(db, task.id, "transition", {"from": cur.value, "to": new.value, **data})

    async def get_task(self, db: AsyncSession, ws: str, task_id: str) -> m.Task:
        t = (await db.execute(select(m.Task).where(m.Task.id == task_id, m.Task.workspace_id == ws))).scalar_one_or_none()
        if not t:
            raise NotFound(f"task '{task_id}' not found")
        return t

    async def _application(self, db: AsyncSession, ws: str, slug: str) -> m.Application | None:
        return (await db.execute(select(m.Application).where(m.Application.workspace_id == ws, m.Application.slug == slug))).scalar_one_or_none()

    # ---- submit & planning -------------------------------------------------------------------
    async def submit(self, ws: str, user: str, request: str, *, application: str | None = None,
                     inputs: dict[str, Any] | None = None, idempotency_key: str | None = None,
                     budget: dict[str, Any] | None = None) -> str:
        if idempotency_key and len(idempotency_key) > 80:
            raise ValidationFailed("idempotency key is longer than 80 characters")
        try:
            return await self._submit(ws, user, request, application, inputs, idempotency_key, budget)
        except IntegrityError:
            if not idempotency_key:
                raise
            async with self._tx() as db:  # lost a race with an identical submit: return the winner
                prev = (await db.execute(select(m.Task).where(m.Task.workspace_id == ws, m.Task.idempotency_key == idempotency_key))).scalars().first()
                if prev:
                    return prev.id
            raise

    async def _submit(self, ws: str, user: str, request: str, application: str | None, inputs: dict[str, Any] | None,
                      idempotency_key: str | None, budget: dict[str, Any] | None) -> str:
        async with self._tx() as db:
            if idempotency_key:
                prev = (await db.execute(select(m.Task).where(m.Task.workspace_id == ws, m.Task.idempotency_key == idempotency_key))).scalars().first()
                if prev:
                    return prev.id
            task = m.Task(workspace_id=ws, user_id=user, request=request, application_slug=application, inputs=inputs or {},
                          idempotency_key=idempotency_key, budget=budget or {})
            db.add(task)
            await db.flush()
            await self._event(db, task.id, "transition", {"from": None, "to": T.CREATED.value})
            findings = scan_untrusted(request)
            if findings:
                await self._event(db, task.id, "note", {"injection_findings": [f.__dict__ for f in findings]})
            await audit(db, workspace_id=ws, actor=user, action="task.create", subject=task.id, detail={"application": application})
            tid = task.id
            try:
                run = await self._plan(db, task, user)
            except Exception as e:
                await self._planning_failed(db, tid, e)
                raise
        if run:
            self._spawn(tid)
        return tid

    async def _planning_failed(self, db: AsyncSession, task_id: str, error: Exception) -> None:
        """If planning had already committed the task, record the failure instead of leaving it in PLANNING."""
        await db.rollback()
        task = (await db.execute(select(m.Task).where(m.Task.id == task_id))).scalar_one_or_none()
        if task and task.state == T.PLANNING.value:
            task.error, task.error_class = f"planning failed: {type(error).__name__}: {error}"[:500], "tool_failure"
            await self._to(db, task, T.FAILED, reason="planning_error")
            await db.commit()

    async def provide_input(self, ws: str, user: str, task_id: str, values: dict[str, Any]) -> m.Task:
        async with self._tx() as db:
            task = await self.get_task(db, ws, task_id)
            if task.state != T.WAITING_FOR_INPUT.value:
                raise Conflict(f"task is {task.state}, not waiting for input")
            task.inputs = {**task.inputs, **values}
            await self._to(db, task, T.PLANNING, provided=sorted(values))
            try:
                run = await self._plan(db, task, user)
            except Exception as e:
                await self._planning_failed(db, task_id, e)
                raise
        if run:
            self._spawn(task_id)
        return task

    async def _plan(self, db: AsyncSession, task: m.Task, user: str) -> bool:
        """Returns True when the task has been moved to RUNNING and should be executed now."""
        if task.state == T.CREATED.value:
            await self._to(db, task, T.PLANNING)
        svc = SkillService(db, task.workspace_id, user)
        cands = await svc.candidates()
        # SQLite allows one writer, so what is written so far is committed before any call that may use the network.
        networked = bool(self.router or self.embedder or self.external_memory)
        if networked:
            await db.commit()
        route, route_note, router_today = await self._route(db, task, cands)
        if networked:
            await db.commit()
        sem = await semantic_scores(self.embedder, task.request, cands) if self.embedder and cands else None
        if networked and await self._left_planning(db, task):
            return False
        first = rank(task.request, cands, application=task.application_slug, available_capabilities=self._caps(), semantic=sem, limit=max(10, len(cands)))
        fractions: dict[str, float] = {}
        missing: dict[str, list[str]] = {}
        resolved: dict[str, Any] = {}
        for r in first:
            if r.excluded:
                continue
            given = self._unseal(task.inputs)
            routed = route.args if route and route.slug == r.candidate.skill_slug else {}
            today = await self._today_for(db, task, r.candidate.skill)
            if routed and today != router_today:  # the router read relative dates against another application's clock
                dates = {i.name for i in r.candidate.skill.inputs if i.type == "date"}
                routed = {k: v for k, v in routed.items() if k not in dates}
            res = resolve(r.candidate.skill, task.request, today=today, provided=given, suggested=routed)
            req = [i.name for i in r.candidate.skill.inputs if i.required]
            fractions[r.candidate.skill_slug] = 1.0 if not req else 1 - len([x for x in res.missing if x in req]) / len(req)
            missing[r.candidate.skill_slug] = res.missing
            resolved[r.candidate.skill_slug] = res
        ranked = rank(task.request, cands, application=task.application_slug, input_fraction=fractions, missing=missing,
                      available_capabilities=self._caps(), semantic=sem, limit=max(10, len(cands)))
        task.plan = {"candidates": [r.to_dict() for r in ranked[:5]], **({"router": route_note} if route_note else {})}
        best: MatchResult | None
        if route is None:
            best = next((r for r in ranked if not r.excluded and r.relevant and r.score >= MIN_MATCH_SCORE), None)
        else:  # the router's choice, including "none of these"; exclusions (disabled, wrong application) still hold
            best = next((r for r in ranked if not r.excluded and r.candidate.skill_slug == route.slug), None)
        if best is None:
            task.inputs = {k: (self.SEAL + self.secrets.seal({"v": v}) if self.secrets and is_sensitive_key(k) and isinstance(v, str) and v and not v.startswith(self.SEAL) else v)
                           for k, v in task.inputs.items()}  # no skill, so no `sensitive` flags: fall back to the name heuristic
            task.error, task.error_class = "No active skill matches this request. Teach AppPilot by recording a demonstration.", "no_skill_match"
            await self._to(db, task, T.FAILED, reason="no_skill_match")
            await self._record_failure(db, task, None, None, None, "no_skill_match", task.error)
            return False
        slug = best.candidate.skill_slug
        res = resolved[slug]
        task.skill_version_id = best.candidate.version_id
        was_sealed = {k for k, v in task.inputs.items() if isinstance(v, str) and v.startswith(self.SEAL)}
        task.inputs = self._seal(best.candidate.skill, {**task.inputs, **res.values}, keep=was_sealed)
        task.plan["selected"] = best.to_dict()
        task.plan["input_sources"] = res.sources
        recalled = [r.to_dict() for r in await recall(db, task.workspace_id, task.request, application=task.application_slug or None, skill=slug)]
        if self.external_memory:
            await db.commit()  # retrieval uses the network too; it runs only once a skill has been chosen
            recalled += [r.to_dict() for r in await external_notes(self.external_memory, redact_text(task.request))]
            if await self._left_planning(db, task):
                return False
        task.plan = {**task.plan, "memory": recalled}  # reassign: the recall query autoflushed, so in-place JSON edits would be lost
        if res.missing:
            task.missing_inputs = res.missing
            await self._to(db, task, T.WAITING_FOR_INPUT, missing=res.missing)
            return False
        task.missing_inputs = []
        skill = best.candidate.skill
        app_slug = task.application_slug or (skill.applications[0].id if skill.applications else None)
        app = await self._application(db, task.workspace_id, app_slug) if app_slug else None
        if app is None:
            task.error, task.error_class = f"Application '{app_slug}' is not registered in this workspace.", "permission_failure"
            await self._to(db, task, T.FAILED, reason="unknown_application")
            await self._record_failure(db, task, skill, None, None, "permission_failure", task.error)
            return False
        task.application_slug = app.slug
        host = urlparse(app.base_url).hostname
        decision = evaluate(skill, granted=app.granted_permissions, allowed_domains=app.allowed_domains, base_url_host=host,
                            approval_policy=self.approval_policy)
        task.plan = {**task.plan, "policy": decision.to_dict()}
        if not decision.allowed:
            task.error, task.error_class = "; ".join(decision.denied_reasons), "permission_failure"
            await self._to(db, task, T.FAILED, reason="policy_denied")
            await self._record_failure(db, task, skill, None, None, "permission_failure", task.error)
            await audit(db, workspace_id=task.workspace_id, actor=user, action="task.denied", subject=task.id, detail=decision.to_dict())
            return False
        if decision.needs_approval:
            await self._request_approval(db, task, skill, slug, decision)
            return False
        await self._to(db, task, T.RUNNING, approvals=[])
        return True

    async def _left_planning(self, db: AsyncSession, task: m.Task) -> bool:
        """Planning released the database, so someone may have cancelled the task. Their decision stands."""
        state = (await db.execute(select(m.Task.state).where(m.Task.id == task.id))).scalar_one()
        if state == T.PLANNING.value:
            return False
        await db.refresh(task)
        return True

    async def _request_approval(self, db: AsyncSession, task: m.Task, skill: Skill, slug: str, decision: PolicyDecision) -> None:
        shown = {k: ("[sealed]" if isinstance(v, str) and v.startswith(self.SEAL) else v) for k, v in task.inputs.items()}
        db.add(m.Approval(workspace_id=task.workspace_id, kind="task_plan", subject_id=task.id,
                          summary=f"Run '{skill.name}' with {len(decision.approval_items)} high-risk step(s)",
                          details={"items": [i.__dict__ for i in decision.approval_items], "inputs": shown, "skill": slug, "version": skill.version}))
        await self._to(db, task, T.WAITING_FOR_APPROVAL, items=[i.step_id for i in decision.approval_items])

    async def _retry(self, db: AsyncSession, task: m.Task, user: str) -> bool:
        """An earlier approval covered one run, so it is not reused. True: start running now. False: waiting for a new approval."""
        for old in (await db.execute(select(m.Approval).where(m.Approval.subject_id == task.id, m.Approval.kind == "task_plan",
                                                              m.Approval.status == "APPROVED"))).scalars():
            old.status = "SUPERSEDED"
        app = await self._application(db, task.workspace_id, task.application_slug or "")
        if task.skill_version_id and app:
            sk, ver = await SkillService(db, task.workspace_id, user).get_version(task.skill_version_id)
            skill = Skill.model_validate(ver.spec)
            decision = evaluate(skill, granted=app.granted_permissions, allowed_domains=app.allowed_domains,
                                base_url_host=urlparse(app.base_url).hostname, approval_policy=self.approval_policy)
            if decision.allowed and decision.needs_approval:
                await self._request_approval(db, task, skill, sk.slug, decision)
                return False
        await self._to(db, task, T.RUNNING, retry_by=user)  # a missing application or a denied policy is refused by _execute
        return True

    async def _route(self, db: AsyncSession, task: m.Task, cands: list[Candidate]) -> tuple[Route | None, dict[str, Any] | None, date | None]:
        """Ask the configured router which skill the request means. A None route means: use local matching.
        Also returns the clock the router was given."""
        if self.router is None or not cands:
            return None, None, None
        plan = task.plan or {}
        previous = plan.get("router") or {}
        if previous:  # re-planning after the user supplied inputs: keep the earlier choice, never a second call
            if previous.get("used"):
                kept = Route(previous.get("skill"), reason="reused")
                return kept, {**previous, "reason": "reused"}, None
            chosen = (plan.get("selected") or {}).get("skill")  # local matching chose it; keep that choice too
            return (Route(chosen, reason="reused") if chosen else None), previous, None
        usable = [c for c in cands if c.enabled and set(c.skill.capabilities) <= self._caps()
                  and not (task.application_slug and c.skill.applications and task.application_slug not in {a.id for a in c.skill.applications})]
        if not usable:
            return None, None, None
        today = await self._today_for(db, task, usable[0].skill)
        if await over_budget(db, task.workspace_id, self.moss_budget_usd):
            log.warning("skill_router_budget_reached", fallback="local matching")
            return None, {"used": False, "fallback": "local matching", "reason": "budget_exceeded"}, None
        try:
            route = await self.router.route(task.request, [(c.skill_slug, c.skill) for c in usable], today=today)
        except ProviderUnavailable as e:
            log.warning("skill_router_unavailable", error=str(e)[:200], fallback="local matching")
            if call := getattr(e, "model_call", None):  # an unusable reply that reported usage was still billed
                db.add(model_usage(task.workspace_id, task.id, "routing", call))
            return None, {"used": False, "fallback": "local matching", "error": str(e)[:200]}, None
        db.add(model_usage(task.workspace_id, task.id, "routing", {"provider": "moss", "model": route.model, "input_tokens": route.input_tokens,
                                                                   "output_tokens": route.output_tokens, "cost_usd": route.cost_usd}))
        return route, {"used": True, "provider": "moss", **route.to_dict()}, today

    async def _today_for(self, db: AsyncSession, task: m.Task, skill: Skill) -> date | None:
        """Demo applications run on a fixed clock (profile['today']); relative dates must resolve against it."""
        if self.today:
            return self.today
        slug = task.application_slug or (skill.applications[0].id if skill.applications else None)
        app = await self._application(db, task.workspace_id, slug) if slug else None
        raw = (app.profile or {}).get("today") if app else None
        return date.fromisoformat(raw) if raw else None

    def _caps(self) -> set[str]:
        return {"browser"}

    # ---- approvals / cancel / human actions ------------------------------------------------
    async def decide_approval(self, ws: str, user: str, approval_id: str, approve: bool, note: str = "") -> m.Approval:
        spawn: str | None = None
        async with self._tx() as db:
            ap = (await db.execute(select(m.Approval).where(m.Approval.id == approval_id, m.Approval.workspace_id == ws))).scalar_one_or_none()
            if not ap:
                raise NotFound(f"approval '{approval_id}' not found")
            if ap.status != "PENDING":
                raise Conflict(f"approval already {ap.status}")
            ap.status, ap.decided_by, ap.decided_at, ap.decision_note = ("APPROVED" if approve else "REJECTED"), user, utcnow(), note
            await audit(db, workspace_id=ws, actor=user, action=f"approval.{ap.status.lower()}", subject=ap.id, detail={"kind": ap.kind, "subject": ap.subject_id})
            if ap.kind == "skill_import" and not approve:
                await SkillService(db, ws, user).reject(ap.subject_id, note or "import rejected")
            if ap.kind == "improvement_proposal":
                draft = ap.details.get("draft_version_id")
                if draft and not approve:
                    await SkillService(db, ws, user).reject(draft, note or "proposal dismissed")
                if approve:  # acknowledging closes the failure cluster; the draft still needs validation + approval
                    for fr in (await db.execute(select(m.FailureRecord).where(m.FailureRecord.workspace_id == ws, m.FailureRecord.skill_slug == ap.details.get("skill"),
                                                                              m.FailureRecord.classification == ap.details.get("classification")))).scalars():
                        fr.final_outcome = "proposal_accepted"
            if ap.kind == "task_plan":
                task = await self.get_task(db, ws, ap.subject_id)
                if task.state == T.WAITING_FOR_APPROVAL.value:
                    if approve:
                        await self._to(db, task, T.RUNNING, approved_by=user, approved_steps=[i["step_id"] for i in ap.details["items"]])
                        spawn = task.id
                    else:
                        task.error, task.error_class = "Plan rejected by user", "permission_failure"
                        await self._to(db, task, T.CANCELLED, reason="approval_rejected")
        if spawn:
            self._spawn(spawn)
        return ap

    async def cancel(self, ws: str, user: str, task_id: str) -> m.Task:
        async with self._tx() as db:
            task = await self.get_task(db, ws, task_id)
            if TaskState(task.state) in TERMINAL:
                raise Conflict(f"task already {task.state}")
            if task.state == T.VERIFYING.value and task_id in self._bg:
                raise Conflict("the run has finished and is being verified; it can no longer be cancelled")
            running = task.state == T.RUNNING.value
            ex = await self._latest_execution(db, task_id) if running else None
            provider_task_id = ex.provider_task_id if ex and task_id in self._bg else None
        if provider_task_id:
            # no transaction is open here: the run has to write its last steps before it can stop
            pt = await self.provider.cancel_task(provider_task_id)
            if pt.status == ProviderStatus.SUCCEEDED:
                raise Conflict("the run finished before it could be cancelled")
            async with self._tx() as db:  # the run loop records the final state
                await audit(db, workspace_id=ws, actor=user, action="task.cancel", subject=task_id)
                await self._event(db, task_id, "note", {"cancel_requested_by": user})
                return await self.get_task(db, ws, task_id)
        async with self._tx() as db:
            task = await self.get_task(db, ws, task_id)
            if TaskState(task.state) in TERMINAL:
                raise Conflict(f"task already {task.state}")
            await audit(db, workspace_id=ws, actor=user, action="task.cancel", subject=task.id)
            ex = await self._latest_execution(db, task_id) if task.state == T.RUNNING.value else None
            if ex and ex.status == "RUNNING" and ex.irreversible_in_flight:
                task.error = "Cancelled after an irreversible step started. Check the application before doing anything else."
                await self._to(db, task, T.NEEDS_INTERVENTION, reason="cancelled", irreversible_step_may_have_run=True, by=user)
                return task
            for ap in (await db.execute(select(m.Approval).where(m.Approval.subject_id == task_id, m.Approval.status == "PENDING"))).scalars():
                ap.status, ap.decided_by, ap.decided_at = "REJECTED", user, utcnow()
            await self._to(db, task, T.CANCELLED, by=user)
            return task

    async def resolve_intervention(self, ws: str, user: str, task_id: str, *, outcome: str, note: str = "",
                                   acknowledge_irreversible: bool = False) -> m.Task:
        """outcome: confirm (human verified it worked) | fail (it did not) | retry."""
        spawn = False
        async with self._tx() as db:
            task = await self.get_task(db, ws, task_id)
            if task.state != T.NEEDS_INTERVENTION.value:
                raise Conflict(f"task is {task.state}, not NEEDS_INTERVENTION")
            await audit(db, workspace_id=ws, actor=user, action=f"task.intervention.{outcome}", subject=task.id, detail={"note": note})
            if outcome == "confirm":
                task.report = {**task.report, "human_confirmed": True, "verified": False, "note": note, "confirmed_by": user}
                await self._to(db, task, T.COMPLETED, human_confirmed=True)
            elif outcome == "fail":
                task.error, task.error_class = note or "Marked failed by user", task.error_class or "state_mismatch"
                await self._to(db, task, T.FAILED, by=user)
            elif outcome == "retry":
                if await self._any_irreversible(db, task_id) and not acknowledge_irreversible:
                    raise Forbidden("An irreversible step may already have run. Check the application state, then retry with acknowledge_irreversible=true.")
                spawn = await self._retry(db, task, user)
            else:
                raise Conflict("outcome must be confirm|fail|retry")
        if spawn:
            self._spawn(task_id)
        return task

    async def _any_irreversible(self, db: AsyncSession, task_id: str) -> bool:
        n = (await db.execute(select(func.count()).select_from(m.Execution).where(m.Execution.task_id == task_id, m.Execution.irreversible_in_flight.is_(True)))).scalar_one()
        return bool(n)

    async def _latest_execution(self, db: AsyncSession, task_id: str) -> m.Execution | None:
        return (await db.execute(select(m.Execution).where(m.Execution.task_id == task_id).order_by(m.Execution.attempt.desc()).limit(1))).scalar_one_or_none()

    # ---- execution --------------------------------------------------------------------------
    def _spawn(self, task_id: str) -> None:
        running = self._bg.get(task_id)
        if running and not running.done():
            return  # never run the same task twice concurrently (double approve / double retry)
        t = asyncio.create_task(self._execute_safe(task_id), name=f"task-{task_id}")
        self._bg[task_id] = t
        t.add_done_callback(lambda _t, i=task_id: self._bg.pop(i, None))  # type: ignore[misc]

    async def wait(self, task_id: str, timeout: float = 60) -> None:
        t = self._bg.get(task_id)
        if t:
            await asyncio.wait_for(asyncio.shield(t), timeout)

    async def _execute_safe(self, task_id: str) -> None:
        try:
            await self._execute(task_id)
        except Exception as e:  # noqa: BLE001 - a task must never hang in RUNNING
            log.error("task.execute.crashed", task_id=task_id, error=str(e), exc_info=True)
            async with self._tx() as db:
                task = (await db.execute(select(m.Task).where(m.Task.id == task_id))).scalar_one()
                if TaskState(task.state) not in TERMINAL and task.state != T.NEEDS_INTERVENTION.value:
                    task.error, task.error_class = f"internal error: {type(e).__name__}: {e}"[:500], "tool_failure"
                    await self._to(db, task, T.NEEDS_INTERVENTION, reason="orchestrator_error")

    async def _execute(self, task_id: str) -> None:
        async with self._tx() as db:
            task = (await db.execute(select(m.Task).where(m.Task.id == task_id))).scalar_one()
            ws, user = task.workspace_id, task.user_id
            if TaskState(task.state) in TERMINAL:
                return  # cancelled (or finished) while queued: do not start a browser run
            svc = SkillService(db, ws, user)
            assert task.skill_version_id
            sk, ver = await svc.get_version(task.skill_version_id)
            skill = Skill.model_validate(ver.spec)
            if not sk.enabled or ver.status not in {"ACTIVE"}:
                task.error, task.error_class = "skill was disabled or changed after planning; re-submit the task", "invalid_input"
                await self._to(db, task, T.FAILED, reason="skill_unavailable")
                return
            app = await self._application(db, ws, task.application_slug or "")
            if app is None:
                task.error, task.error_class = "the application was removed after the task was planned", "permission_failure"
                await self._to(db, task, T.FAILED, reason="application_removed")
                return
            now_policy = evaluate(skill, granted=app.granted_permissions, allowed_domains=app.allowed_domains,
                                  base_url_host=urlparse(app.base_url).hostname, approval_policy=self.approval_policy)
            if not now_policy.allowed:
                task.error, task.error_class = "permissions changed since planning: " + "; ".join(now_policy.denied_reasons), "permission_failure"
                await self._to(db, task, T.FAILED, reason="policy_denied_at_run")
                return
            try:  # DNS may have changed since the application was registered
                for h in {urlparse(app.base_url).hostname or "", *app.allowed_domains} - {""}:
                    refuse_metadata_host(h)
            except ValueError as e:
                task.error, task.error_class = f"application host refused at run time: {e}", "permission_failure"
                await self._to(db, task, T.FAILED, reason="blocked_host")
                return
            approval = (await db.execute(select(m.Approval).where(m.Approval.subject_id == task_id, m.Approval.status == "APPROVED"))).scalars().first()
            approved = [i["step_id"] for i in approval.details["items"]] if approval else []
            attempt = ((await db.execute(select(func.coalesce(func.max(m.Execution.attempt), 0)).where(m.Execution.task_id == task_id))).scalar_one()) + 1
            ex = m.Execution(task_id=task_id, workspace_id=ws, provider=self.provider.name, attempt=attempt, started_at=utcnow())
            db.add(ex)
            await db.flush()
            ex_id, inputs, base_url, version_id, slug = ex.id, self._unseal(task.inputs), app.base_url, ver.id, sk.slug
            allowed = list(app.allowed_domains) or [urlparse(app.base_url).hostname or ""]
            timeout = int(task.budget.get("max_runtime_s", self.default_timeout_s))
        irreversible_ids = {s.id for s in skill.execution.steps if s.irreversible}

        async def on_step(kind: str, data: dict[str, Any]) -> None:
            # Awaited by the provider BEFORE the step proceeds, so "an irreversible step may have run"
            # is durable before the risky action can happen.
            if kind != "step_started":
                return
            async with self._tx() as d2:
                row = (await d2.execute(select(m.Execution).where(m.Execution.id == ex_id))).scalar_one()
                row.last_started_step = str(data["step_id"])
                if str(data["step_id"]) in irreversible_ids:
                    row.irreversible_in_flight = True

        req = TaskRequest(kind="skill_run", skill=skill, inputs=inputs, base_url=base_url, allowed_hosts=allowed,
                          approved_step_ids=approved, timeout_s=timeout, max_steps=self.max_steps, idempotency_key=f"{task_id}:{attempt}", headless=self.headless,
                          on_step_event=on_step)
        t0 = utcnow()
        async with self._tx() as db:  # last look before the browser starts: a cancel in the window must win
            if TaskState((await db.execute(select(m.Task.state).where(m.Task.id == task_id))).scalar_one()) in TERMINAL:
                return
        pt = await self.provider.create_task(req)
        async with self._tx() as db:
            ex = (await db.execute(select(m.Execution).where(m.Execution.id == ex_id))).scalar_one()
            ex.provider_task_id, ex.is_mock = pt.id, self.provider.capabilities.is_mock
            state = TaskState((await db.execute(select(m.Task.state).where(m.Task.id == task_id))).scalar_one())
        if state != T.RUNNING:  # cancelled while the provider was starting, before there was an id to cancel
            if self.provider.capabilities.supports_cancel:
                await self.provider.cancel_task(pt.id)
            async with self._tx() as db:
                ex = (await db.execute(select(m.Execution).where(m.Execution.id == ex_id))).scalar_one()
                ex.status, ex.ended_at = ProviderStatus.CANCELLED.value, utcnow()
                await self._event(db, task_id, "note", {"provider_run_cancelled": pt.id, "irreversible_step_may_have_run": ex.irreversible_in_flight})
            return
        seen = 0
        while True:
            try:
                pt = await self.provider.wait_for_completion(pt.id, timeout_s=self.poll_s)
            except TimeoutError:
                pt = await self.provider.get_task(pt.id)
            # Decide BEFORE saving: pt can be a live object that finishes while the save is awaited, and
            # stopping on that newer status would drop the steps added after the saved snapshot.
            finished = pt.status in {ProviderStatus.SUCCEEDED, ProviderStatus.FAILED, ProviderStatus.CANCELLED, ProviderStatus.TIMED_OUT, ProviderStatus.NEEDS_APPROVAL}
            seen = await self._persist_progress(task_id, ex_id, pt, seen, irreversible_ids)
            if finished:
                break
        duration_ms = int((utcnow() - t0).total_seconds() * 1000)
        trace = await self.provider.get_trace(pt.id)
        await self._finish(task_id, ex_id, version_id, slug, skill, pt, inputs, base_url, allowed, duration_ms, trace.model_dump(mode="json") if trace else None)

    async def _persist_progress(self, task_id: str, ex_id: str, pt: ProviderTask, seen: int,
                                irreversible_ids: set[str] | None = None) -> int:
        """Irreversibility is looked up in the skill SPEC by step id — a step that has started but not
        finished has no StepResult yet, which is exactly the dangerous window."""
        irr = irreversible_ids or set()
        steps = list(pt.steps)  # snapshot: the provider appends to the live list while we await DB calls below
        async with self._tx() as db:
            ex = (await db.execute(select(m.Execution).where(m.Execution.id == ex_id))).scalar_one()
            ex.last_started_step = pt.last_started_step or ex.last_started_step
            ex.steps = [s.model_dump(mode="json") for s in steps]
            if (pt.last_started_step in irr) or any(s.step_id in irr or s.irreversible for s in steps):
                ex.irreversible_in_flight = True
            for s in steps[seen:]:
                await self._event(db, task_id, "step", s.model_dump(mode="json"))
        return len(steps)

    async def _finish(self, task_id: str, ex_id: str, version_id: str, slug: str, skill: Skill, pt: ProviderTask,
                      inputs: dict[str, Any], base_url: str, allowed: list[str], duration_ms: int, trace: dict[str, Any] | None) -> None:
        verification = None
        if pt.status == ProviderStatus.SUCCEEDED:
            async with self._tx() as db:
                task = (await db.execute(select(m.Task).where(m.Task.id == task_id))).scalar_one()
                await self._to(db, task, T.VERIFYING)
                allow_model = not await over_budget(db, task.workspace_id, self.moss_budget_usd)
            try:
                verification = await self.verifier.verify(skill, pt, inputs, base_url=base_url, allowed_hosts=allowed, allow_model=allow_model)
            except Exception as e:  # noqa: BLE001 - a verifier crash must not lose the run; the result stays UNVERIFIED
                log.error("verification.crashed", task_id=task_id, error=type(e).__name__, exc_info=True)
                verification = None
        async with self._tx() as db:
            task = (await db.execute(select(m.Task).where(m.Task.id == task_id))).scalar_one()
            ex = (await db.execute(select(m.Execution).where(m.Execution.id == ex_id))).scalar_one()
            ex.status, ex.ended_at, ex.duration_ms = pt.status.value, utcnow(), duration_ms
            ex.trace_ref = None
            if trace and self.trace_dir:
                try:
                    self.trace_dir.mkdir(parents=True, exist_ok=True)
                    path = self.trace_dir / f"{ex_id}.json"
                    await asyncio.to_thread(path.write_text, json.dumps(trace, default=str), encoding="utf-8")
                    ex.trace_ref = str(path)
                except OSError as e:  # a full disk must not fail the task result
                    log.warning("trace.save_failed", error=type(e).__name__)
            task.outputs = pt.outputs
            svc = SkillService(db, task.workspace_id, task.user_id)
            verified = bool(verification and verification.verified)
            if verification:
                for call in verification.model_calls:
                    db.add(model_usage(task.workspace_id, task_id, "verification", call))
                db.add(m.VerificationResult(task_id=task_id, workspace_id=task.workspace_id, status=verification.status.value,
                                            confidence=verification.confidence, report=verification.model_dump(mode="json")))
            task.report = {"skill": slug, "version": skill.version, "provider": pt.provider, "is_mock": pt.is_mock,
                           "agent_reported_success": bool(verification.agent_reported_success) if verification else False,
                           "provider_status": pt.status.value, "observed": verification.observed if verification else {},
                           "verification_status": verification.status.value if verification else "UNVERIFIED",
                           "verified": verified, "outputs": pt.outputs, "duration_ms": duration_ms,
                           "failed_checks": verification.failed_checks if verification else [],
                           "missing_evidence": verification.missing_evidence if verification else [],
                           "human_reason": verification.human_reason if verification else pt.error}
            await svc.record_run(version_id, completed=pt.status == ProviderStatus.SUCCEEDED, verified=verified, duration_ms=duration_ms)
            db.add(m.UsageRecord(workspace_id=task.workspace_id, task_id=task_id, provider=pt.provider, kind="execution",
                                 units={"duration_ms": duration_ms, "steps": len(pt.steps)}, cost_usd=pt.cost.amount if pt.cost else None))
            failed_step = next((s for s in pt.steps if s.status == "failed"), None)
            if pt.status == ProviderStatus.SUCCEEDED:
                if verified:
                    await self._to(db, task, T.COMPLETED, verified=True)
                elif verification and verification.status == VerificationStatus.FAILED:
                    task.error, task.error_class = f"verification failed: {verification.failed_checks}", "verification_failure"
                    await self._to(db, task, T.VERIFICATION_FAILED, failed_checks=verification.failed_checks)
                    await self._record_failure(db, task, skill, None, None, "verification_failure", task.error)
                else:
                    task.error_class = None
                    await self._to(db, task, T.NEEDS_INTERVENTION, reason=verification.human_reason if verification else "unverified")
            elif pt.status == ProviderStatus.CANCELLED:
                if ex.irreversible_in_flight:
                    task.error = "Cancelled after an irreversible step started. Check the application before doing anything else."
                    await self._to(db, task, T.NEEDS_INTERVENTION, reason="cancelled", irreversible_step_may_have_run=True)
                else:
                    await self._to(db, task, T.CANCELLED, by="user")
            elif pt.status == ProviderStatus.TIMED_OUT:
                task.error, task.error_class = pt.error or "timed out", "timeout"
                if ex.irreversible_in_flight:
                    await self._to(db, task, T.NEEDS_INTERVENTION, reason="timeout", irreversible_step_may_have_run=True)
                else:
                    await self._to(db, task, T.TIMED_OUT)
                await self._record_failure(db, task, skill, failed_step.step_id if failed_step else pt.last_started_step, None, "timeout", task.error)
            elif pt.status == ProviderStatus.NEEDS_APPROVAL:
                # A provider-side approval wait is a human decision, not a run failure: it goes to the
                # intervention (human confirm / fail / retry) flow without polluting the failure cluster.
                task.error, task.error_class = pt.error or "the provider paused, waiting for approval", "provider_approval"
                await self._to(db, task, T.NEEDS_INTERVENTION, reason="provider_needs_approval")
            else:  # FAILED
                cls = classify(pt.error_code, action=failed_step.action if failed_step else None,
                               previously_succeeded=(await self._previously_succeeded(db, task, skill.version)))
                task.error, task.error_class = pt.error or "provider failed", cls
                irreversible = bool(failed_step and failed_step.irreversible) or bool(ex.irreversible_in_flight)
                await self._record_failure(db, task, skill, failed_step.step_id if failed_step else None, failed_step, cls, task.error)
                await self._to(db, task, T.NEEDS_INTERVENTION if irreversible else T.FAILED,
                               reason=cls, irreversible_step_may_have_run=irreversible)

    async def _previously_succeeded(self, db: AsyncSession, task: m.Task, version: str) -> bool:
        if not task.skill_version_id:
            return False
        v = (await db.execute(select(m.SkillVersion).where(m.SkillVersion.id == task.skill_version_id))).scalar_one()
        return v.verified_successes > 0

    async def _record_failure(self, db: AsyncSession, task: m.Task, skill: Skill | None, step: str | None, step_result: Any,
                              cls: str, error: str | None) -> None:
        prev = {"url": step_result.url, "action": step_result.action} if step_result is not None else {}
        db.add(m.FailureRecord(workspace_id=task.workspace_id, task_id=task.id, skill_slug=skill.id if skill else None,
                               skill_version=skill.version if skill else None, failed_step=step, classification=cls,
                               error=(error or "")[:1000], previous_observation=prev, final_outcome="open"))
        if skill is not None:
            await remember_outcome(db, task.workspace_id, skill.id, task.application_slug, f"Failed ({cls}){f' at step {step}' if step else ''}: {(error or '')[:120]}")

    # ---- restart recovery ---------------------------------------------------------------------
    async def recover(self) -> int:
        """Called once at startup. Anything left RUNNING/VERIFYING lost its worker; never auto-retry."""
        n = 0
        async with self._tx() as db:
            for t in (await db.execute(select(m.Task).where(m.Task.state == T.PLANNING.value))).scalars().all():
                t.error, t.error_class = "Interrupted by a server restart while planning; nothing was run. Submit it again.", "tool_failure"
                await self._to(db, t, T.FAILED, reason="restart_recovery")
                n += 1
            rows = (await db.execute(select(m.Task).where(m.Task.state.in_([T.RUNNING.value, T.VERIFYING.value])))).scalars().all()
            for t in rows:
                if t.id in self._bg:
                    continue
                ex = await self._latest_execution(db, t.id)
                risky = bool(ex and ex.irreversible_in_flight)
                if ex and not risky and ex.last_started_step is None and t.skill_version_id:
                    # No progress was ever recorded (provider without step callbacks, or crash before the first
                    # step). If the skill has any irreversible step we cannot rule it out → treat as risky.
                    ver = (await db.execute(select(m.SkillVersion).where(m.SkillVersion.id == t.skill_version_id))).scalar_one_or_none()
                    if ver and any(s.get("irreversible") for s in (ver.spec.get("execution", {}).get("steps", []))):
                        risky = True
                        ex.irreversible_in_flight = True
                if ex and ex.status == "RUNNING":
                    ex.status, ex.ended_at = "INTERRUPTED", utcnow()
                if ex is not None and ex.provider_task_id and self.provider.capabilities.supports_cancel:
                    # best-effort: an orphaned in-flight provider task (Moss cloud task) must not keep running after a crash
                    with contextlib.suppress(Exception):  # noqa: BLE001 - recovery must not fail on a provider hiccup
                        await self.provider.cancel_task(ex.provider_task_id)
                t.error, t.error_class = "Interrupted by a server restart.", "tool_failure"
                await self._to(db, t, T.NEEDS_INTERVENTION, reason="restart_recovery", irreversible_step_may_have_run=risky,
                               last_started_step=ex.last_started_step if ex else None)
                await audit(db, workspace_id=t.workspace_id, actor="system", action="task.recovered", subject=t.id, detail={"irreversible_in_flight": risky})
                n += 1
        return n

    async def shutdown(self) -> None:
        for t in list(self._bg.values()):
            t.cancel()
        await asyncio.gather(*self._bg.values(), return_exceptions=True)
