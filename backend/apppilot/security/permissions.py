"""Permission & approval policy. Skills *request* permissions; only the application grant decides."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from apppilot.core.errors import PermissionDenied
from apppilot.skills.spec import READ_ONLY_ACTIONS, Risk, Skill, Step
from apppilot.skills.validation import required_permissions


@dataclass
class ApprovalItem:
    step_id: str
    action: str
    risk: str
    irreversible: bool
    description: str


@dataclass
class PolicyDecision:
    allowed: bool
    needs_approval: bool
    approval_items: list[ApprovalItem] = field(default_factory=list)
    denied_reasons: list[str] = field(default_factory=list)
    risk: str = "LOW"

    def to_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "needs_approval": self.needs_approval, "risk": self.risk,
                "denied_reasons": self.denied_reasons,
                "approval_items": [i.__dict__ for i in self.approval_items]}


def always_needs_approval(step: Step) -> bool:
    """The rule the runner enforces at the step. The planning policy asks for at least these, so the two cannot disagree."""
    return step.risk == Risk.HIGH or step.irreversible


def evaluate(skill: Skill, *, granted: list[str], allowed_domains: list[str], base_url_host: str | None,
             approval_policy: str = "high_only") -> PolicyDecision:
    d = PolicyDecision(allowed=True, needs_approval=False, risk=skill.max_risk.value)
    missing = required_permissions(skill) - set(granted)
    # browser_submit is satisfied per-step through explicit approval, so it is not a grant requirement
    missing.discard("browser_submit")
    if missing:
        d.allowed = False
        d.denied_reasons.append(f"application does not grant: {sorted(missing)}")
    if base_url_host and allowed_domains and not any(base_url_host == a or base_url_host.endswith("." + a) for a in allowed_domains):
        d.allowed = False
        d.denied_reasons.append(f"host {base_url_host} not in allowed domains")
    for s in skill.execution.steps:
        medium_too = approval_policy == "medium_and_high" and s.action not in READ_ONLY_ACTIONS and s.risk.rank >= Risk.MEDIUM.rank
        if always_needs_approval(s) or medium_too:
            d.approval_items.append(ApprovalItem(
                step_id=s.id, action=s.action.value, risk=s.risk.value, irreversible=s.irreversible,
                description=s.note or (s.target.describe() if s.target else s.action.value)))
    d.needs_approval = bool(d.approval_items)
    return d


def enforce(d: PolicyDecision) -> None:
    if not d.allowed:
        raise PermissionDenied("; ".join(d.denied_reasons), details=d.to_dict())
