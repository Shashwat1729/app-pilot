"""Improvement proposals from recurring failures (deterministic; no model rewrites a skill).

A proposal is either (a) a *draft revision* carrying a mechanical patch (currently: a longer step timeout for a
recurring timeout) or (b) advice only (re-demonstrate a step, review a check…). Either way nothing changes
behaviour until a human validates and approves the new version: the normal lifecycle IS the regression gate,
because validation re-runs the version's stored scenarios plus unseen inputs with independent verification.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apppilot.core.errors import NotFound
from apppilot.db import models as m
from apppilot.learning.failures import Cluster, cluster
from apppilot.skills.service import SkillService
from apppilot.skills.spec import Skill

DEFAULT_STEP_TIMEOUT_MS = 8000
MAX_TIMEOUT_MS = 60_000

ADVICE = {
    "element_identification_failure": "The locator for this step no longer finds a unique element. Re-demonstrate the step so fresh locators are captured.",
    "application_change": "A locator that used to work stopped working: the application probably changed. Re-demonstrate the step and diff the revision.",
    "state_mismatch": "The page was not in the expected state. Check for a missing earlier step, a changed workflow or a race; consider adding a wait_for.",
    "parameter_error": "Inputs were missing or malformed. Review the input definitions, defaults and the examples in the skill description.",
    "verification_failure": "The run finished but independent checks disagreed. Review the verification rules against what the application really shows.",
    "navigation_failure": "Navigation failed. Check the application base URL, allowed domains and any login requirement.",
    "permission_failure": "The application grant or domain allow-list blocked the run. Review the application permissions.",
    "tool_failure": "Infrastructure errors, not a skill defect. Check the browser/provider health before editing the skill.",
    "timeout": "Steps time out repeatedly. A longer timeout was proposed; also check application performance.",
    "incorrect_interpretation": "The request was routed to the wrong skill or inputs. Add intent phrases or tighten the skill description.",
}


@dataclass
class Proposal:
    key: str
    skill: str
    step: str | None
    classification: str
    count: int
    suggestion: str
    patch: str | None  # machine-applicable change, if any

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def propose(cl: Cluster) -> Proposal:
    patch = "raise_step_timeout" if cl.classification == "timeout" and cl.step else None
    return Proposal(key=f"{cl.skill}:{cl.step}:{cl.classification}", skill=cl.skill, step=cl.step, classification=cl.classification,
                    count=cl.count, suggestion=ADVICE.get(cl.classification, "Review the failing step."), patch=patch)


def apply_patch(skill: Skill, p: Proposal) -> Skill | None:
    if p.patch != "raise_step_timeout":
        return None
    new = skill.model_copy(deep=True)
    step = next((s for s in new.execution.steps if s.id == p.step), None)
    if step is None:
        return None
    cur = step.timeout_ms or DEFAULT_STEP_TIMEOUT_MS
    if cur >= MAX_TIMEOUT_MS:
        return None
    step.timeout_ms = min(cur * 2, MAX_TIMEOUT_MS)
    return new


class ImprovementService:
    def __init__(self, db: AsyncSession, ws: str, user: str) -> None:
        self.db, self.ws, self.user = db, ws, user

    async def generate(self, min_count: int = 2) -> list[dict[str, Any]]:
        """Idempotent: a proposal key that already has a pending proposal is not duplicated."""
        fails = (await self.db.execute(select(m.FailureRecord).where(m.FailureRecord.workspace_id == self.ws, m.FailureRecord.final_outcome == "open"))).scalars().all()
        pending = {a.details.get("key") for a in (await self.db.execute(select(m.Approval).where(
            m.Approval.workspace_id == self.ws, m.Approval.kind == "improvement_proposal", m.Approval.status == "PENDING"))).scalars()}
        sv = SkillService(self.db, self.ws, self.user)
        made: list[dict[str, Any]] = []
        for cl in cluster(fails, min_count=min_count):
            p = propose(cl)
            if p.key in pending:
                continue
            draft_id: str | None = None
            try:
                skill_row = await sv.get_skill(p.skill)
                active = next((v for v in await sv.versions(skill_row) if v.id == skill_row.active_version_id), None)
            except NotFound:
                continue
            if active is not None:
                revised = apply_patch(Skill.model_validate(active.spec), p)
                if revised is not None:
                    v = await sv.new_revision(active.id, revised, change=f"proposal: {p.suggestion[:100]}")
                    draft_id = v.id
            ap = m.Approval(workspace_id=self.ws, kind="improvement_proposal", subject_id=draft_id or p.skill,
                            summary=f"{p.skill}: {p.classification} × {p.count}" + (f" at {p.step}" if p.step else ""),
                            details={**p.to_dict(), "draft_version_id": draft_id, "task_ids": cl.task_ids})
            self.db.add(ap)
            made.append(ap.details | {"approval_id": ap.id})
        await self.db.flush()
        return made
