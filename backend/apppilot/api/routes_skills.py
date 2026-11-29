from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.api.deps import Ctx, get_ctx, get_db, page, svc
from apppilot.api.serializers import approval_out, version_out
from apppilot.core.errors import Conflict, NotFound, ValidationFailed
from apppilot.db import models as m
from apppilot.db.audit import audit
from apppilot.learning.adapters import OracleAdapter
from apppilot.learning.service import LearningService
from apppilot.skills import signing
from apppilot.skills.package import export_package, inspect_package, require_integrity
from apppilot.skills.service import SkillService, diff_skills
from apppilot.skills.spec import Skill

router = APIRouter(tags=["skills"])
MAX_IMPORT = 6 * 1024 * 1024


def _spec_or_422(raw: dict[str, Any]) -> Skill:
    try:
        return Skill.model_validate(raw)
    except Exception as e:  # noqa: BLE001 - pydantic details are the useful message
        raise ValidationFailed(f"invalid skill spec: {e}") from e


async def _summary(svc_: SkillService, s: m.Skill, cur: m.SkillVersion | None) -> dict[str, Any]:
    spec = cur.spec if cur else {}
    return {"slug": s.slug, "name": s.name, "description": s.description, "enabled": s.enabled, "active_version_id": s.active_version_id,
            "current": version_out(cur) if cur else None, "applications": [a["id"] for a in spec.get("applications", [])],
            "permissions": spec.get("permissions", []), "inputs": [i["name"] for i in spec.get("inputs", [])],
            "outputs": [o["name"] for o in spec.get("expected_outputs", [])], "steps": len(spec.get("execution", {}).get("steps", []))}


@router.get("/skills")
async def list_skills(q: str | None = None, status: str | None = None, pg: tuple[int, int] = Depends(page), ctx: Ctx = Depends(get_ctx),
                      db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    sv = SkillService(db, ctx.ws, ctx.user)
    total, rows = await sv.list(q=q, status=status, offset=pg[1], limit=pg[0])
    return {"total": total, "items": [await _summary(sv, s, v) for s, v in rows]}


@router.get("/skills-schema")
async def skill_schema() -> dict[str, Any]:
    """JSON Schema of Skill Spec v1 (generated from the pydantic model, so it cannot drift)."""
    return Skill.model_json_schema()


@router.get("/skills/{slug}")
async def get_skill(slug: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    sv = SkillService(db, ctx.ws, ctx.user)
    s = await sv.get_skill(slug)
    vs = await sv.versions(s)
    cur = next((v for v in vs if v.id == s.active_version_id), None) or (vs[-1] if vs else None)
    return {**await _summary(sv, s, cur), "versions": [version_out(v) for v in reversed(vs)]}


@router.get("/skills/versions/{version_id}")
async def get_version(version_id: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    sv = SkillService(db, ctx.ws, ctx.user)
    s, v = await sv.get_version(version_id)
    tests = (await db.execute(select(m.SkillTest).where(m.SkillTest.version_id == v.id))).scalars().all()
    return {**version_out(v, full=True), "slug": s.slug,
            "tests": [{"scenario_id": t.scenario_id, "origin": t.origin, "inputs": t.inputs, "expected": t.expected, "last_status": t.last_status,
                       "last_detail": t.last_detail} for t in tests]}


class SpecIn(BaseModel):
    spec: dict[str, Any]
    change: str = ""


class RevisionIn(SpecIn):
    bump: Literal["major", "minor", "patch"] = "patch"


@router.put("/skills/versions/{version_id}")
async def edit_draft(version_id: str, body: SpecIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    v = await SkillService(db, ctx.ws, ctx.user).update_draft(version_id, _spec_or_422(body.spec), change=body.change or None)
    await db.commit()
    return version_out(v, full=True)


@router.post("/skills/versions/{version_id}/revision", status_code=201)
async def new_revision(version_id: str, body: RevisionIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    v = await SkillService(db, ctx.ws, ctx.user).new_revision(version_id, _spec_or_422(body.spec), change=body.change or "revision", bump=body.bump)
    await db.commit()
    return version_out(v, full=True)


class ValidateIn(BaseModel):
    extra_inputs: list[dict[str, Any]] = Field(default_factory=list)
    allow_replay_only: bool = False
    approved_steps: list[str] = Field(default_factory=list)
    unseen: int = Field(default=2, ge=0, le=10)


@router.post("/skills/versions/{version_id}/validate")
async def validate(version_id: str, body: ValidateIn, request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    if body.approved_steps or body.allow_replay_only:
        ctx.require_admin()  # granting step approvals / accepting weak evidence is a reviewer decision
    s = svc(request)
    sv = SkillService(db, ctx.ws, ctx.user)
    _, ver = await sv.get_version(version_id)
    skill = Skill.model_validate(ver.spec)
    app = (await db.execute(select(m.Application).where(m.Application.workspace_id == ctx.ws, m.Application.slug == (skill.applications[0].id if skill.applications else "")))).scalar_one_or_none()
    oracle = (app.profile or {}).get("oracle") if app else None
    if body.approved_steps:
        await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="skill.validate.approve_steps", subject=version_id, detail={"steps": body.approved_steps})
        await db.commit()  # keep no write transaction open while the browser suite runs
    ls = LearningService(db, ctx.ws, ctx.user, s.provider, s.verifier, adapter=OracleAdapter(oracle) if oracle else None,
                         moss_budget_usd=s.settings.moss_budget_usd)
    rep = await ls.validate(version_id, extra_inputs=body.extra_inputs, unseen=body.unseen, approved_steps=set(body.approved_steps),
                            allow_replay_only=body.allow_replay_only)
    await db.commit()
    return rep.to_dict()


class NoteIn(BaseModel):
    note: str = ""
    activate: bool = True


@router.post("/skills/versions/{version_id}/approve")
async def approve(version_id: str, body: NoteIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()  # lifecycle decisions are made by an administrator/reviewer, never by a plain member
    sv = SkillService(db, ctx.ws, ctx.user)
    v = await (sv.approve_and_activate(version_id, body.note) if body.activate else sv.approve(version_id, human=True, note=body.note))
    await db.commit()
    return version_out(v)


@router.post("/skills/versions/{version_id}/activate")
async def activate(version_id: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()  # lifecycle decisions are made by an administrator/reviewer, never by a plain member
    v = await SkillService(db, ctx.ws, ctx.user).activate(version_id)
    await db.commit()
    return version_out(v)


@router.post("/skills/versions/{version_id}/reject")
async def reject(version_id: str, body: NoteIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()  # lifecycle decisions are made by an administrator/reviewer, never by a plain member
    v = await SkillService(db, ctx.ws, ctx.user).reject(version_id, body.note)
    await db.commit()
    return version_out(v)


@router.post("/skills/{slug}/disable")
async def disable(slug: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()  # lifecycle decisions are made by an administrator/reviewer, never by a plain member
    sv = SkillService(db, ctx.ws, ctx.user)
    s = await sv.disable(slug)
    await db.commit()
    return {"slug": s.slug, "enabled": s.enabled}


@router.post("/skills/{slug}/enable")
async def enable(slug: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()  # lifecycle decisions are made by an administrator/reviewer, never by a plain member
    s = await SkillService(db, ctx.ws, ctx.user).enable(slug)
    await db.commit()
    return {"slug": s.slug, "enabled": s.enabled}


class RollbackIn(BaseModel):
    to_version: str | None = None


@router.post("/skills/{slug}/rollback")
async def rollback(slug: str, body: RollbackIn, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    ctx.require_admin()  # lifecycle decisions are made by an administrator/reviewer, never by a plain member
    v = await SkillService(db, ctx.ws, ctx.user).rollback(slug, body.to_version)
    await db.commit()
    return version_out(v)


@router.delete("/skills/{slug}", status_code=204)
async def delete_skill(slug: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> Response:
    ctx.require_admin()  # lifecycle decisions are made by an administrator/reviewer, never by a plain member
    await SkillService(db, ctx.ws, ctx.user).delete(slug)
    await db.commit()
    return Response(status_code=204)


@router.get("/skills/{slug}/diff")
async def diff(slug: str, from_version: str, to_version: str, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    sv = SkillService(db, ctx.ws, ctx.user)
    vs = {v.version: v for v in await sv.versions(await sv.get_skill(slug))}
    if from_version not in vs or to_version not in vs:
        raise NotFound("version not found")
    return diff_skills(Skill.model_validate(vs[from_version].spec), Skill.model_validate(vs[to_version].spec))


def _key_path(request: Request) -> Path:
    return Path(svc(request).settings.data_dir) / ".signing.key"


@router.get("/signing/key")
async def signing_key(request: Request, ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    """This installation's public signing key. Share the fingerprint out-of-band so others can add it to TRUSTED_SIGNERS."""
    return {**signing.public_info(signing.load_or_create_key(_key_path(request))), "trusted_signers": svc(request).settings.trusted_signers}


@router.get("/skills/{slug}/export")
async def export(slug: str, request: Request, version: str | None = None, sign: bool = False, include_demo: bool = False, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> Response:
    sv = SkillService(db, ctx.ws, ctx.user)
    s = await sv.get_skill(slug)
    vs = await sv.versions(s)
    v = next((x for x in vs if x.version == version), None) if version else next((x for x in vs if x.id == s.active_version_id), None) or (vs[-1] if vs else None)
    if v is None:
        raise NotFound("no such version")
    if v.status in {"DRAFT", "VALIDATING", "REJECTED"}:
        raise Conflict("only tested/approved versions can be exported")
    await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="skill.export", subject=v.id, detail={"slug": slug, "version": v.version})
    await db.commit()
    key = signing.load_or_create_key(_key_path(request)) if sign else None
    data = export_package(Skill.model_validate(v.spec), status=v.status, signing_key=key, signer_name=ctx.user if sign else "", include_demo_values=include_demo)
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{slug}-{v.version}.skill"'})


@router.post("/skills/import", status_code=201)
async def import_package(request: Request, ctx: Ctx = Depends(get_ctx), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Body = raw .skill bytes. Never installs: creates a DRAFT version plus a pending approval carrying the inspection report."""
    cl = request.headers.get("content-length") or "0"
    if not cl.isdigit() or int(cl) > MAX_IMPORT:
        raise ValidationFailed("package missing or too large")
    svc(request).limiter.check(f"{ctx.user}:import")
    buf = bytearray()
    async for chunk in request.stream():  # cap while streaming: a chunked upload has no Content-Length to trust
        buf += chunk
        if len(buf) > MAX_IMPORT:
            raise ValidationFailed("package missing or too large")
    data = bytes(buf)
    if not data:
        raise ValidationFailed("package missing or too large")
    skill, insp = inspect_package(data, trusted_signers=frozenset(svc(request).settings.trusted_signers))
    require_integrity(insp)
    if insp.validation_errors:
        raise ValidationFailed("package failed validation", details=insp.to_dict())
    sv = SkillService(db, ctx.ws, ctx.user)
    _, v = await sv.create_draft(skill, change=f"imported from {skill.provenance.imported_from}", imported_from=skill.provenance.imported_from)
    ap = m.Approval(workspace_id=ctx.ws, kind="skill_import", subject_id=v.id, summary=f"Import '{skill.name}' {skill.version} by {skill.author}",
                    details={"inspection": insp.to_dict()})
    db.add(ap)
    await audit(db, workspace_id=ctx.ws, actor=ctx.user, action="skill.import", subject=v.id, detail={"id": skill.id, "author": skill.author, "permissions": skill.permissions})
    await db.commit()
    return {"version": version_out(v), "inspection": insp.to_dict(), "approval": approval_out(ap),
            "next": "Review the permissions, then validate the draft in a sandbox before approving."}
