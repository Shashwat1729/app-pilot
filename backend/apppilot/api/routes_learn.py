from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin, urlparse

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.api.deps import Ctx, get_ctx, get_db, iso, page, svc
from apppilot.api.serializers import app_out, version_out
from apppilot.core.errors import Conflict, NotFound, ValidationFailed
from apppilot.core.util import new_id
from apppilot.db import models as m
from apppilot.db.audit import audit
from apppilot.execution.runner import host_allowed
from apppilot.learning.demo_seed import record_crm_demonstration, seed_demo_apps
from apppilot.learning.extraction import ExtractionOptions
from apppilot.learning.service import LearningService
from apppilot.observation.recorder import DemonstrationRecorder, GuidedDemonstration
from apppilot.security.netguard import refuse_metadata_host
from apppilot.skills.risk import HIGH_RE, classify, id_floor
from apppilot.skills.spec import READ_ONLY_ACTIONS, Action, Risk, Target
from apppilot.traces.schema import Trace

router = APIRouter(tags=["learning"])
PERMS = {"browser_read", "browser_write", "browser_submit"}


_DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9\-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9\-]*[a-z0-9])?)*$", re.I)


# ---- applications -------------------------------------------------------------------------------
class AppIn(BaseModel):
    slug: str = Field(pattern=r"^[a-z][a-z0-9\-]{1,58}$")
    name: str = Field(min_length=2, max_length=120)
    base_url: str
    allowed_domains: list[str] = Field(default_factory=list)
    granted_permissions: list[str] = Field(default_factory=lambda: ["browser_read"])
    profile: dict[str, Any] = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        u = urlparse(v)
        if u.scheme not in {"http", "https"} or not u.hostname:
            raise ValueError("base_url must be an http(s) URL")
        refuse_metadata_host(u.hostname)
        return v.rstrip("/")

    @field_validator("allowed_domains")
    @classmethod
    def _domains(cls, v: list[str]) -> list[str]:
        for d in v:
            if not _DOMAIN.fullmatch(d):
                raise ValueError(f"'{d}' is not a bare host name (no scheme, path or port)")
            refuse_metadata_host(d)
        return v

    @field_validator("granted_permissions")
    @classmethod
    def _perms(cls, v: list[str]) -> list[str]:
        bad = set(v) - PERMS
        if bad:
            raise ValueError(f"unknown permissions {sorted(bad)}")
        return v


@router.get("/applications")
async def list_apps(ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = (await db.execute(select(m.Application).where(m.Application.workspace_id == ctx.ws).order_by(m.Application.name))).scalars().all()
    return {"items": [app_out(a) for a in rows]}


@router.post("/applications", status_code=201)
async def create_app_(body: AppIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()
    if (await db.execute(select(m.Application).where(m.Application.workspace_id == ctx.ws, m.Application.slug == body.slug))).scalar_one_or_none():
        raise Conflict(f"application '{body.slug}' already exists")
    host = urlparse(body.base_url).hostname or ""
    a = m.Application(workspace_id=ctx.ws, slug=body.slug, name=body.name, base_url=body.base_url, allowed_domains=body.allowed_domains or [host],
                      granted_permissions=body.granted_permissions, profile=body.profile)
    db.add(a)
    await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="application.create", subject=body.slug, detail={"base_url": body.base_url, "permissions": body.granted_permissions})
    await db.commit()
    return app_out(a)


class AppPatch(BaseModel):
    name: str | None = None
    allowed_domains: list[str] | None = Field(default=None, min_length=1)  # an empty allowlist is not allowed
    granted_permissions: list[str] | None = None
    profile: dict[str, Any] | None = None

    @field_validator("allowed_domains")
    @classmethod
    def _domains(cls, v: list[str] | None) -> list[str] | None:
        for d in v or []:
            if not _DOMAIN.fullmatch(d):
                raise ValueError(f"'{d}' is not a bare host name (no scheme, path or port)")
            refuse_metadata_host(d)
        return v


@router.patch("/applications/{slug}")
async def patch_app(slug: str, body: AppPatch, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()
    a = (await db.execute(select(m.Application).where(m.Application.workspace_id == ctx.ws, m.Application.slug == slug))).scalar_one_or_none()
    if not a:
        raise NotFound(f"application '{slug}' not found")
    if body.granted_permissions is not None:
        if set(body.granted_permissions) - PERMS:
            raise ValidationFailed("unknown permission")
        a.granted_permissions = body.granted_permissions
    for f in ("name", "allowed_domains", "profile"):
        v = getattr(body, f)
        if v is not None:
            setattr(a, f, v)
    await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="application.update", subject=slug, detail=body.model_dump(exclude_none=True))
    await db.commit()
    return app_out(a)


@router.delete("/applications/{slug}", status_code=204)
async def delete_app(slug: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> Response:
    ctx.require_admin()
    a = (await db.execute(select(m.Application).where(m.Application.workspace_id == ctx.ws, m.Application.slug == slug))).scalar_one_or_none()
    if not a:
        raise NotFound(f"application '{slug}' not found")
    await db.delete(a)
    await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="application.delete", subject=slug)
    await db.commit()
    return Response(status_code=204)


# ---- demonstrations -----------------------------------------------------------------------------
class StartDemoIn(BaseModel):
    application: str
    intent: str = Field(min_length=3, max_length=300)
    start_url: str | None = None
    headless: bool = False  # a real person drives it, so a visible window by default


class GuidedAction(BaseModel):
    action: Action
    target: Target | None = None
    value: str | None = None
    note: str | None = None


class GuidedIn(BaseModel):
    application: str
    intent: str = Field(min_length=3, max_length=300)
    start_url: str | None = None
    actions: list[GuidedAction] = Field(min_length=1, max_length=60)


def _demo_out(d: m.Demonstration) -> dict[str, Any]:
    return {"id": d.id, "application": d.application_slug, "mode": d.mode, "intent": d.intent, "status": d.status, "event_count": d.event_count,
            "skill_version_id": d.skill_version_id, "extraction_report": d.extraction_report, "created_at": iso(d.created_at)}


async def _app_or_404(db: AsyncSession, ws: str, slug: str) -> m.Application:
    a = (await db.execute(select(m.Application).where(m.Application.workspace_id == ws, m.Application.slug == slug))).scalar_one_or_none()
    if not a:
        raise NotFound(f"application '{slug}' not found")
    return a


def _trace_path(request: Request, demo_id: str) -> Path:
    p = svc(request).settings.data_dir / "traces"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{demo_id}.json"


async def _save_trace(request: Request, db: AsyncSession, d: m.Demonstration, trace: Trace) -> None:
    path = _trace_path(request, d.id)
    await asyncio.to_thread(path.write_text, trace.model_dump_json(), encoding="utf-8")
    d.trace_ref, d.trace_hash, d.event_count, d.status = str(path), trace.content_hash(), len(trace.events), "STOPPED"


@router.get("/demonstrations")
async def list_demos(pg: tuple[int, int] = Depends(page), ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = (await db.execute(select(m.Demonstration).where(m.Demonstration.workspace_id == ctx.ws).order_by(m.Demonstration.created_at.desc()).limit(pg[0]).offset(pg[1]))).scalars().all()
    return {"items": [_demo_out(d) for d in rows]}


def start_url_for(base_url: str, allowed: list[str], requested: str) -> str:
    """The recorder opens this in a real browser, so only http(s) on the application's own hosts: never file:, data: or another site."""
    url = urljoin(base_url + "/", requested)
    if not host_allowed(url, allowed):
        raise ValidationFailed("start_url must be an http(s) address on one of the application's allowed domains")
    return url


@router.post("/demonstrations", status_code=201)
async def start_demo(body: StartDemoIn, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    s = svc(request)
    s.limiter.check(f"{ctx.user}:learn")
    app = await _app_or_404(db, ctx.ws, body.application)
    start = start_url_for(app.base_url, list(app.allowed_domains), body.start_url or (app.profile or {}).get("start_path", "/"))
    sess = await s.runtime.new_session(headless=body.headless)
    demo_id = ""
    try:
        await sess.restrict_hosts(list(app.allowed_domains))
        rec = DemonstrationRecorder(sess, application=app.slug, intent=body.intent)
        await rec.start(start)
        # written only now: an uncommitted insert would keep SQLite's write lock while the browser starts
        d = m.Demonstration(workspace_id=ctx.ws, application_slug=app.slug, mode="browser", intent=body.intent, status="RECORDING")
        db.add(d)
        await db.flush()
        demo_id = d.id
        s.recordings[demo_id] = (rec, sess)
        await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="demonstration.start", subject=demo_id, detail={"application": app.slug})
        await db.commit()
    except Exception:
        s.recordings.pop(demo_id, None)
        await sess.close()  # never leave a browser that no demonstration row can stop
        raise
    return _demo_out(d)


@router.post("/demonstrations/{demo_id}/stop")
async def stop_demo(demo_id: str, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    s = svc(request)
    d = (await db.execute(select(m.Demonstration).where(m.Demonstration.id == demo_id, m.Demonstration.workspace_id == ctx.ws))).scalar_one_or_none()
    if not d:
        raise NotFound("demonstration not found")
    live = s.recordings.pop(demo_id, None)
    if d.status != "RECORDING" or live is None:
        raise Conflict("demonstration is not being recorded")
    rec, sess = live
    try:
        trace = await rec.stop()
    finally:
        await sess.close()
    await _save_trace(request, db, d, trace)
    await db.commit()
    return _demo_out(d)


@router.post("/demonstrations/guided", status_code=201)
async def guided_demo(body: GuidedIn, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Instructed demonstration: AppPilot performs each listed action in a controlled browser and records before/after evidence."""
    s = svc(request)
    s.limiter.check(f"{ctx.user}:learn")
    app = await _app_or_404(db, ctx.ws, body.application)
    for a in body.actions:  # validate EVERYTHING before the first action touches the app: a late refusal must not leave earlier writes behind
        if a.action not in READ_ONLY_ACTIONS and "browser_write" not in app.granted_permissions:
            raise ValidationFailed("this application does not grant 'browser_write'; guided demonstrations may only read")
        t = a.target
        desc = " ".join(re.sub(r"[_\-]", " ", x) for x in ((t.name, t.text, t.label) if t else ()) if x)
        ids = " ".join(x for x in ((t.test_id, t.css) if t else ()) if x)
        url = urlparse(a.value) if a.action == Action.NAVIGATE and a.value else None
        if (classify(a.action, desc)[0] == Risk.HIGH or classify(a.action, re.sub(r"[_\-]", " ", ids))[0] == Risk.HIGH or id_floor(a.action, ids)[0] == Risk.HIGH
                or (url and HIGH_RE.search(re.sub(r"[_\-/.=&?]", " ", url.path + " " + url.query)))
                or (a.action == Action.PRESS and (a.value or "").strip().lower() in {"enter", "return"})):  # Enter can submit a form that was never risk-checked
            raise ValidationFailed("guided demonstrations cannot perform HIGH-risk, destructive or form-submitting (Enter) actions; "
                                   "record them in a browser demonstration and approve them when the skill is validated")
    sess = await s.runtime.new_session()
    try:
        await sess.restrict_hosts(list(app.allowed_domains))
        g = GuidedDemonstration(sess, base_url=app.base_url, application=app.slug, intent=body.intent)
        await g.apply(Action.NAVIGATE, value=body.start_url or (app.profile or {}).get("start_path", "/"))
        for a in body.actions:
            await g.apply(a.action, a.target, a.value, a.note)
        trace = g.finish()
    finally:
        await sess.close()
    # written only now, for the same reason as in start_demo
    d = m.Demonstration(workspace_id=ctx.ws, application_slug=app.slug, mode="guided", intent=body.intent, status="RECORDING")
    db.add(d)
    await db.flush()
    await _save_trace(request, db, d, trace)
    await db.commit()
    return _demo_out(d)


class ExtractIn(BaseModel):
    skill_id: str = Field(pattern=r"^[a-z][a-z0-9\-]{1,62}$")
    name: str = Field(min_length=2, max_length=120)
    description: str = ""
    param_names: dict[str, str] = Field(default_factory=dict)
    intent_phrases: list[str] = Field(default_factory=list)


@router.post("/demonstrations/{demo_id}/extract", status_code=201)
async def extract(demo_id: str, body: ExtractIn, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    s = svc(request)
    d = (await db.execute(select(m.Demonstration).where(m.Demonstration.id == demo_id, m.Demonstration.workspace_id == ctx.ws))).scalar_one_or_none()
    if not d:
        raise NotFound("demonstration not found")
    if d.status not in {"STOPPED", "EXTRACTED"} or not d.trace_ref:
        raise Conflict("stop the recording before extracting")
    trace = Trace.model_validate(json.loads(await asyncio.to_thread(Path(d.trace_ref).read_text, encoding="utf-8")))
    ls = LearningService(db, ctx.ws, ctx.user, s.provider, s.verifier, moss_budget_usd=s.settings.moss_budget_usd)
    opts = ExtractionOptions(skill_id=body.skill_id, name=body.name, description=body.description, application_id=d.application_slug,
                             param_names=body.param_names, intent_phrases=body.intent_phrases, author=ctx.user)
    _, v, _rep = await ls.learn_from_trace(trace, opts, mode=d.mode, demonstration=d)
    await db.commit()
    return {"demonstration": _demo_out(d), "version": version_out(v, full=True)}


@router.get("/demonstrations/{demo_id}/trace")
async def get_trace(demo_id: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()  # the raw trace holds page text from the demonstration
    d = (await db.execute(select(m.Demonstration).where(m.Demonstration.id == demo_id, m.Demonstration.workspace_id == ctx.ws))).scalar_one_or_none()
    if not d or not d.trace_ref:
        raise NotFound("no trace for this demonstration")
    return json.loads(await asyncio.to_thread(Path(d.trace_ref).read_text, encoding="utf-8"))  # type: ignore[no-any-return]


@router.delete("/demonstrations/{demo_id}", status_code=204)
async def discard_demo(demo_id: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> Response:
    d = (await db.execute(select(m.Demonstration).where(m.Demonstration.id == demo_id, m.Demonstration.workspace_id == ctx.ws))).scalar_one_or_none()
    if not d:
        raise NotFound("demonstration not found")
    if d.status == "RECORDING":
        raise Conflict("stop the recording before discarding it")
    if d.skill_version_id:
        raise Conflict("a skill was extracted from this demonstration and cites it as evidence; delete the skill first")
    if d.trace_ref:
        await asyncio.to_thread(Path(d.trace_ref).unlink, missing_ok=True)
    await db.delete(d)
    await db.commit()
    return Response(status_code=204)


# ---- demo bootstrap ----------------------------------------------------------------------------
@router.post("/demo/bootstrap", status_code=201)
async def bootstrap(request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Registers the five demo apps and runs the real pipeline once: record → extract → validate on unseen records → activate."""
    ctx.require_admin()
    s = svc(request)
    if not s.settings.demo_apps_enabled:
        raise Conflict("demo applications are disabled")
    base = s.settings.public_base_url.rstrip("/")
    created = await seed_demo_apps(db, ctx.ws, base)
    await db.commit()
    from apppilot.learning.adapters import OracleAdapter
    from apppilot.learning.demo_seed import DEMO_APPS
    from apppilot.skills.service import SkillService
    sv = SkillService(db, ctx.ws, ctx.user)
    try:
        existing = await sv.get_skill("process-enquiry")
        return {"apps_created": created, "skill": existing.slug, "status": "already_present"}
    except NotFound:
        pass
    trace = await record_crm_demonstration(s.runtime, base)
    ls = LearningService(db, ctx.ws, ctx.user, s.provider, s.verifier, adapter=OracleAdapter(DEMO_APPS["mini-crm"]["oracle"]),
                         moss_budget_usd=s.settings.moss_budget_usd)
    opts = ExtractionOptions(skill_id="process-enquiry", name="Process customer enquiry", application_id="mini-crm", author=ctx.user,
                             description="Find a customer's enquiry, capture contact details, categorise, set status and add a note.",
                             param_names={"Search enquiries": "customer_name"},
                             intent_phrases=["process customer enquiry", "update enquiry status", "categorise enquiry"])
    demo = m.Demonstration(workspace_id=ctx.ws, application_slug="mini-crm", mode="browser", intent=trace.intent or opts.name, status="STOPPED")
    db.add(demo)
    await db.flush()
    await _save_trace(request, db, demo, trace)
    _, v, _ = await ls.learn_from_trace(trace, opts, demonstration=demo)
    await db.commit()
    rep = await ls.validate(v.id, unseen=2)
    await db.commit()
    activated = False
    if rep.passed:
        await sv.approve_and_activate(v.id, "bootstrap demo skill (validated on unseen records)")
        await db.commit()
        activated = True
    return {"apps_created": created, "skill": "process-enquiry", "version_id": v.id, "validation": rep.to_dict(), "activated": activated}


@router.post("/demo/bootstrap-expenses", status_code=201)
async def bootstrap_expenses(request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Teaches the expense-claim form from one real demonstration, then validates it on receipt-shaped inputs the demonstration never used."""
    ctx.require_admin()
    s = svc(request)
    if not s.settings.demo_apps_enabled:
        raise Conflict("demo applications are disabled")
    base = s.settings.public_base_url.rstrip("/")
    created = await seed_demo_apps(db, ctx.ws, base)
    await db.commit()
    from apppilot.learning.adapters import OracleAdapter
    from apppilot.learning.demo_seed import DEMO_APPS, record_expense_demonstration
    from apppilot.skills.service import SkillService
    sv = SkillService(db, ctx.ws, ctx.user)
    try:
        existing = await sv.get_skill("submit-expense")
        return {"apps_created": created, "skill": existing.slug, "status": "already_present"}
    except NotFound:
        pass
    trace = await record_expense_demonstration(s.runtime, base)
    ls = LearningService(db, ctx.ws, ctx.user, s.provider, s.verifier, adapter=OracleAdapter(DEMO_APPS["expense-claims"]["oracle"]),
                         moss_budget_usd=s.settings.moss_budget_usd)
    opts = ExtractionOptions(skill_id="submit-expense", name="Submit expense claim", application_id="expense-claims", author=ctx.user,
                             description="Enter one receipt (merchant, date, total, category) into the expense claim form and submit it.",
                             param_names={"Merchant": "merchant", "Receipt date": "date", "Total amount (USD)": "amount"},
                             intent_phrases=["submit expense claim", "file a receipt", "enter receipt in expense form"])
    demo = m.Demonstration(workspace_id=ctx.ws, application_slug="expense-claims", mode="browser", intent=trace.intent or opts.name, status="STOPPED")
    db.add(demo)
    await db.flush()
    await _save_trace(request, db, demo, trace)
    _, v, _ = await ls.learn_from_trace(trace, opts, demonstration=demo)
    await db.commit()
    unseen = [{"merchant": "Metro Transit", "date": "2026-09-14", "amount": "38.53", "category": "Travel"},
              {"merchant": "Office Depot", "date": "2026-07-15", "amount": "64.59", "category": "Supplies"}]
    rep = await ls.validate(v.id, extra_inputs=unseen)
    await db.commit()
    activated = False
    if rep.passed:
        await sv.approve_and_activate(v.id, "bootstrap expense skill (validated on two receipt-shaped inputs)")
        await db.commit()
        activated = True
    return {"apps_created": created, "skill": "submit-expense", "version_id": v.id, "validation": rep.to_dict(), "activated": activated}


_ = new_id, Literal
