from __future__ import annotations

from typing import Any

from apppilot.api.deps import iso
from apppilot.core.redaction import redact_deep
from apppilot.db import models as m


def task_out(t: m.Task) -> dict[str, Any]:
    return {"id": t.id, "request": t.request, "state": t.state, "application": t.application_slug, "skill_version_id": t.skill_version_id,
            "plan": t.plan, "inputs": redact_deep({k: ("[sealed]" if isinstance(v, str) and v.startswith("sealed:") else v) for k, v in t.inputs.items()}), "missing_inputs": t.missing_inputs, "outputs": redact_deep(t.outputs),
            "report": redact_deep(t.report), "error": t.error, "error_class": t.error_class, "created_at": iso(t.created_at),
            "updated_at": iso(t.updated_at), "user_id": t.user_id}


def version_out(v: m.SkillVersion, *, full: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"id": v.id, "version": v.version, "status": v.status, "change_description": v.change_description, "created_by": v.created_by,
           "approved_by": v.approved_by, "created_at": iso(v.created_at), "runs": v.runs, "successes": v.successes,
           "verified_successes": v.verified_successes, "avg_duration_ms": int(v.total_duration_ms / v.runs) if v.runs else None,
           "verified_rate": round(v.verified_successes / v.runs, 3) if v.runs else None, "imported_from": v.imported_from,
           "parent_version_id": v.parent_version_id, "spec_hash": v.spec_hash}
    if full:
        out["spec"] = v.spec
        out["validation"] = v.validation
    return out


def execution_out(e: m.Execution) -> dict[str, Any]:
    return {"id": e.id, "task_id": e.task_id, "provider": e.provider, "attempt": e.attempt, "status": e.status, "steps": e.steps,
            "last_started_step": e.last_started_step, "irreversible_in_flight": e.irreversible_in_flight, "is_mock": e.is_mock,
            "started_at": iso(e.started_at), "ended_at": iso(e.ended_at), "duration_ms": e.duration_ms}


def app_out(a: m.Application) -> dict[str, Any]:
    return {"id": a.id, "slug": a.slug, "name": a.name, "base_url": a.base_url, "allowed_domains": a.allowed_domains,
            "granted_permissions": a.granted_permissions, "profile": a.profile, "is_demo": a.is_demo, "created_at": iso(a.created_at)}


def approval_out(a: m.Approval) -> dict[str, Any]:
    return {"id": a.id, "kind": a.kind, "subject_id": a.subject_id, "status": a.status, "summary": a.summary, "details": redact_deep(a.details),
            "decided_by": a.decided_by, "decided_at": iso(a.decided_at), "decision_note": a.decision_note, "created_at": iso(a.created_at)}
