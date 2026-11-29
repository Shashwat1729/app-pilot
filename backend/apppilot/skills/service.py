"""Skill library service: persistence, lifecycle, versioning, rollback, stats, diff.

Invariants:
* only DRAFT/TESTED/REJECTED versions are editable; anything APPROVED+ is immutable;
* TESTED → APPROVED needs a human actor, a clean validation and passing tests;
* exactly one ACTIVE version per skill; activating deprecates the previous one;
* a failed run never edits a skill (improvements arrive as a new draft revision).
"""
from __future__ import annotations

import builtins
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.core.errors import Conflict, InvalidTransition, NotFound, ValidationFailed
from apppilot.core.util import canonical_json, sha256_hex, utcnow
from apppilot.db import models as m
from apppilot.db.audit import audit
from apppilot.skills.matching import Candidate
from apppilot.skills.spec import Skill, SkillStatus, bump_version, version_tuple
from apppilot.skills.validation import validate_skill, version_in_range

S = SkillStatus
TRANSITIONS: dict[SkillStatus, set[SkillStatus]] = {
    S.DRAFT: {S.VALIDATING, S.REJECTED},
    S.VALIDATING: {S.TESTED, S.DRAFT, S.REJECTED},
    S.TESTED: {S.APPROVED, S.DRAFT, S.REJECTED, S.VALIDATING},
    S.APPROVED: {S.ACTIVE, S.DEPRECATED},
    S.ACTIVE: {S.DEPRECATED, S.DISABLED},
    S.DEPRECATED: {S.ACTIVE},  # rollback
    S.DISABLED: {S.ACTIVE, S.DEPRECATED},
    S.REJECTED: {S.DRAFT},
}
EDITABLE = {S.DRAFT.value, S.TESTED.value, S.REJECTED.value}


def spec_hash(skill: Skill) -> str:
    d = skill.model_dump(mode="json", exclude={"created_at", "updated_at"})
    return sha256_hex(canonical_json(d))


class SkillService:
    def __init__(self, db: AsyncSession, workspace_id: str, actor: str) -> None:
        self.db, self.ws, self.actor = db, workspace_id, actor

    # ---- queries ------------------------------------------------------------------------------
    async def get_skill(self, slug_or_id: str) -> m.Skill:
        row = (await self.db.execute(select(m.Skill).where(m.Skill.workspace_id == self.ws,
                                                            (m.Skill.slug == slug_or_id) | (m.Skill.id == slug_or_id)))).scalar_one_or_none()
        if not row:
            raise NotFound(f"skill '{slug_or_id}' not found")
        return row

    async def get_version(self, version_id: str) -> tuple[m.Skill, m.SkillVersion]:
        v = (await self.db.execute(select(m.SkillVersion).where(m.SkillVersion.id == version_id))).scalar_one_or_none()
        if not v:
            raise NotFound(f"skill version '{version_id}' not found")
        s = (await self.db.execute(select(m.Skill).where(m.Skill.id == v.skill_id, m.Skill.workspace_id == self.ws))).scalar_one_or_none()
        if not s:  # also covers cross-workspace access
            raise NotFound(f"skill version '{version_id}' not found")
        return s, v

    async def versions(self, skill: m.Skill) -> list[m.SkillVersion]:
        rows = (await self.db.execute(select(m.SkillVersion).where(m.SkillVersion.skill_id == skill.id))).scalars().all()
        return sorted(rows, key=lambda v: version_tuple(v.version))

    async def list(self, *, q: str | None = None, status: str | None = None, offset: int = 0, limit: int = 50) -> tuple[int, list[tuple[m.Skill, m.SkillVersion | None]]]:
        stmt = select(m.Skill).where(m.Skill.workspace_id == self.ws)
        if q:
            stmt = stmt.where(m.Skill.name.ilike(f"%{q}%") | m.Skill.slug.ilike(f"%{q}%") | m.Skill.description.ilike(f"%{q}%"))
        rows = (await self.db.execute(stmt.order_by(m.Skill.created_at.desc()))).scalars().all()
        out: list[tuple[m.Skill, m.SkillVersion | None]] = []
        for s in rows:
            vs = await self.versions(s)
            current = next((v for v in vs if v.id == s.active_version_id), None) or (vs[-1] if vs else None)
            if status and not any(v.status == status for v in vs):
                continue
            out.append((s, current))
        return len(out), out[offset: offset + limit]

    # ---- creation & edits ---------------------------------------------------------------------
    async def create_draft(self, skill: Skill, *, change: str = "initial version", imported_from: str | None = None,
                           parent_version_id: str | None = None) -> tuple[m.Skill, m.SkillVersion]:
        rep = validate_skill(skill)
        if not rep.ok:
            raise ValidationFailed("skill failed validation", details={"errors": rep.errors, "warnings": rep.warnings})
        row = (await self.db.execute(select(m.Skill).where(m.Skill.workspace_id == self.ws, m.Skill.slug == skill.id))).scalar_one_or_none()
        if row is None:
            row = m.Skill(workspace_id=self.ws, slug=skill.id, name=skill.name, description=skill.description)
            self.db.add(row)
            await self.db.flush()
        else:
            existing = {v.version for v in await self.versions(row)}
            if skill.version in existing:
                raise Conflict(f"version {skill.version} of '{skill.id}' already exists; published versions are immutable")
        v = m.SkillVersion(skill_id=row.id, version=skill.version, status=S.DRAFT.value, spec=skill.model_dump(mode="json"),
                           spec_hash=spec_hash(skill), change_description=change, created_by=self.actor,
                           parent_version_id=parent_version_id, imported_from=imported_from,
                           validation={"semantic": {"errors": rep.errors, "warnings": rep.warnings}})
        self.db.add(v)
        await self.db.flush()
        await self._sync_tests(v, skill)
        await audit(self.db, workspace_id=self.ws, actor=self.actor, action="skill.version.create", subject=v.id,
                    detail={"slug": row.slug, "version": v.version, "imported_from": imported_from})
        return row, v

    async def _sync_tests(self, v: m.SkillVersion, skill: Skill) -> None:
        await self.db.execute(delete(m.SkillTest).where(m.SkillTest.version_id == v.id))
        for t in skill.tests:
            self.db.add(m.SkillTest(version_id=v.id, scenario_id=t.id, inputs=t.inputs, expected=t.expected_outputs, origin=t.origin))
        await self.db.flush()

    async def update_draft(self, version_id: str, skill: Skill, *, change: str | None = None) -> m.SkillVersion:
        s, v = await self.get_version(version_id)
        if v.status not in EDITABLE:
            raise Conflict(f"version {v.version} is {v.status}; published versions are immutable — create a revision instead")
        if skill.id != s.slug or skill.version != v.version:
            raise ValidationFailed("id/version cannot change when editing a draft")
        rep = validate_skill(skill)
        if not rep.ok:
            raise ValidationFailed("skill failed validation", details={"errors": rep.errors, "warnings": rep.warnings})
        v.spec = skill.model_dump(mode="json")
        v.spec_hash = spec_hash(skill)
        v.status = S.DRAFT.value  # any edit invalidates earlier test results
        v.validation = {"semantic": {"errors": rep.errors, "warnings": rep.warnings}}
        if change:
            v.change_description = change
        s.name, s.description = skill.name, skill.description
        await self._sync_tests(v, skill)
        await audit(self.db, workspace_id=self.ws, actor=self.actor, action="skill.version.edit", subject=v.id, detail={"hash": v.spec_hash})
        return v

    async def new_revision(self, version_id: str, edited: Skill, *, change: str, bump: str = "patch") -> m.SkillVersion:
        s, base = await self.get_version(version_id)
        latest = (await self.versions(s))[-1]
        edited = edited.model_copy(deep=True)
        edited.id = s.slug
        edited.version = bump_version(latest.version, bump)  # type: ignore[arg-type]
        edited.provenance.parent_version = base.version
        edited.provenance.source = "revision" if edited.provenance.source != "import" else "import"
        edited.updated_at = utcnow()
        _, v = await self.create_draft(edited, change=change, parent_version_id=base.id)
        return v

    # ---- lifecycle ----------------------------------------------------------------------------
    async def _set(self, s: m.Skill, v: m.SkillVersion, new: SkillStatus, detail: dict[str, Any] | None = None) -> None:
        cur = SkillStatus(v.status)
        if new not in TRANSITIONS[cur]:
            raise InvalidTransition(f"cannot move {cur.value} → {new.value}", details={"allowed": sorted(x.value for x in TRANSITIONS[cur])})
        v.status = new.value
        await audit(self.db, workspace_id=self.ws, actor=self.actor, action=f"skill.{new.value.lower()}", subject=v.id,
                    detail={"slug": s.slug, "version": v.version, **(detail or {})})

    async def record_validation(self, version_id: str, *, passed: bool, report: dict[str, Any]) -> m.SkillVersion:
        s, v = await self.get_version(version_id)
        if v.status in {S.DRAFT.value, S.TESTED.value}:
            await self._set(s, v, S.VALIDATING)
        if v.status != S.VALIDATING.value:
            raise InvalidTransition(f"version is {v.status}, not VALIDATING")
        v.validation = {**(v.validation or {}), "tests": report, "passed": passed, "at": utcnow().isoformat(), "spec_hash": v.spec_hash}
        await self._set(s, v, S.TESTED if passed else S.DRAFT, {"passed": passed})
        return v

    async def approve(self, version_id: str, *, human: bool, note: str = "") -> m.SkillVersion:
        s, v = await self.get_version(version_id)
        if not human:
            raise Conflict("promotion requires an explicit human approval")
        if v.status != S.TESTED.value or not (v.validation or {}).get("passed"):
            raise Conflict("only a TESTED version with passing validation can be approved")
        if (v.validation or {}).get("spec_hash") not in {None, v.spec_hash}:
            raise Conflict("the skill changed after it was validated; re-run validation before approving")
        rep = validate_skill(Skill.model_validate(v.spec))
        if not rep.ok:
            raise ValidationFailed("skill failed validation", details={"errors": rep.errors})
        await self._set(s, v, S.APPROVED, {"note": note})
        v.approved_by = self.actor
        return v

    async def _check_dependencies(self, v: m.SkillVersion) -> None:
        """A skill that declares dependencies can only go live once each is an ACTIVE, enabled skill in a matching version."""
        for d in Skill.model_validate(v.spec).dependencies:
            dep = (await self.db.execute(select(m.Skill).where(m.Skill.workspace_id == self.ws, m.Skill.slug == d.skill_id))).scalar_one_or_none()
            dv = await self.db.get(m.SkillVersion, dep.active_version_id) if dep and dep.active_version_id else None
            if not dep or not dep.enabled or not dv or dv.status != S.ACTIVE.value or not version_in_range(dv.version, d.version_range):
                raise Conflict(f"dependency '{d.skill_id}' ({d.version_range}) is not an active skill in this workspace")

    async def activate(self, version_id: str) -> m.SkillVersion:
        s, v = await self.get_version(version_id)
        await self._check_dependencies(v)
        if s.active_version_id and s.active_version_id != v.id:
            _, old = await self.get_version(s.active_version_id)
            if old.status == S.ACTIVE.value:
                await self._set(s, old, S.DEPRECATED, {"superseded_by": v.version})
        await self._set(s, v, S.ACTIVE)
        s.active_version_id = v.id
        s.enabled = True
        return v

    async def approve_and_activate(self, version_id: str, note: str = "") -> m.SkillVersion:
        await self.approve(version_id, human=True, note=note)
        return await self.activate(version_id)

    async def reject(self, version_id: str, note: str = "") -> m.SkillVersion:
        s, v = await self.get_version(version_id)
        await self._set(s, v, S.REJECTED, {"note": note})
        return v

    async def disable(self, slug: str) -> m.Skill:
        s = await self.get_skill(slug)
        if s.active_version_id:
            _, v = await self.get_version(s.active_version_id)
            if v.status == S.ACTIVE.value:
                await self._set(s, v, S.DISABLED)
        s.enabled = False
        return s

    async def enable(self, slug: str) -> m.Skill:
        s = await self.get_skill(slug)
        if s.active_version_id:
            _, v = await self.get_version(s.active_version_id)
            if v.status == S.DISABLED.value:
                await self._set(s, v, S.ACTIVE)
        s.enabled = True
        return s

    async def rollback(self, slug: str, to_version: str | None = None) -> m.SkillVersion:
        s = await self.get_skill(slug)
        vs = await self.versions(s)
        cur = next((v for v in vs if v.id == s.active_version_id), None)
        if to_version:
            target = next((v for v in vs if v.version == to_version or v.id == to_version), None)
        else:
            older = [v for v in vs if v.status == S.DEPRECATED.value and (not cur or version_tuple(v.version) < version_tuple(cur.version))]
            target = older[-1] if older else None
        if target is None or target.status != S.DEPRECATED.value:
            raise Conflict("no earlier deprecated version available to roll back to")
        if cur and cur.status in {S.ACTIVE.value, S.DISABLED.value}:
            await self._set(s, cur, S.DEPRECATED, {"rolled_back_to": target.version})
        await self._set(s, target, S.ACTIVE, {"rollback": True})
        s.active_version_id = target.id
        s.enabled = True
        return target

    async def delete(self, slug: str) -> None:
        s = await self.get_skill(slug)
        vids = [v.id for v in await self.versions(s)]
        await self.db.execute(delete(m.SkillTest).where(m.SkillTest.version_id.in_(vids)))
        await self.db.execute(delete(m.FailureRecord).where(m.FailureRecord.workspace_id == self.ws, m.FailureRecord.skill_slug == s.slug))
        await self.db.execute(delete(m.Memory).where(m.Memory.workspace_id == self.ws, m.Memory.layer == "skill", m.Memory.scope_key == s.slug))
        await self.db.delete(s)
        await audit(self.db, workspace_id=self.ws, actor=self.actor, action="skill.delete", subject=slug, detail={"versions": len(vids)})

    # ---- stats & retrieval --------------------------------------------------------------------
    async def record_run(self, version_id: str, *, completed: bool, verified: bool, duration_ms: int) -> None:
        _, v = await self.get_version(version_id)
        v.runs += 1
        v.successes += int(completed)
        v.verified_successes += int(verified)
        v.total_duration_ms += duration_ms

    async def candidates(self, application: str | None = None) -> builtins.list[Candidate]:
        rows = (await self.db.execute(select(m.Skill).where(m.Skill.workspace_id == self.ws, m.Skill.active_version_id.is_not(None)))).scalars().all()
        out: list[Candidate] = []
        for s in rows:
            assert s.active_version_id
            _, v = await self.get_version(s.active_version_id)
            if v.status != S.ACTIVE.value:
                continue
            fails = (await self.db.execute(select(func.count()).select_from(m.FailureRecord).where(
                m.FailureRecord.workspace_id == self.ws, m.FailureRecord.skill_slug == s.slug,
                m.FailureRecord.skill_version == v.version))).scalar_one()
            out.append(Candidate(skill=Skill.model_validate(v.spec), skill_slug=s.slug, version_id=v.id, runs=v.runs,
                                 verified_successes=v.verified_successes,
                                 failure_penalty=min(1.0, fails / max(1, v.runs)) if v.runs else 0.0, enabled=s.enabled))
        return out


def diff_skills(a: Skill, b: Skill) -> dict[str, Any]:
    def by_id(items: list[Any]) -> dict[str, dict[str, Any]]:
        return {i.id: i.model_dump(mode="json") for i in items}

    sa, sb = by_id(a.execution.steps), by_id(b.execution.steps)
    ia = {i.name: i.model_dump(mode="json") for i in a.inputs}
    ib = {i.name: i.model_dump(mode="json") for i in b.inputs}
    ca, cb = by_id(a.verification.checks), by_id(b.verification.checks)
    return {
        "from": a.version, "to": b.version,
        "steps": {"added": sorted(set(sb) - set(sa)), "removed": sorted(set(sa) - set(sb)),
                  "changed": sorted(k for k in set(sa) & set(sb) if sa[k] != sb[k]),
                  "order_changed": [s.id for s in a.execution.steps if s.id in sb] != [s.id for s in b.execution.steps if s.id in sa]},
        "inputs": {"added": sorted(set(ib) - set(ia)), "removed": sorted(set(ia) - set(ib)),
                   "changed": sorted(k for k in set(ia) & set(ib) if ia[k] != ib[k])},
        "checks": {"added": sorted(set(cb) - set(ca)), "removed": sorted(set(ca) - set(cb)),
                   "changed": sorted(k for k in set(ca) & set(cb) if ca[k] != cb[k])},
        "permissions": {"added": sorted(set(b.permissions) - set(a.permissions)), "removed": sorted(set(a.permissions) - set(b.permissions))},
        "max_risk": [a.max_risk.value, b.max_risk.value],
    }
