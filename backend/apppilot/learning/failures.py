"""Failure classification and failure-clustering for improvement proposals."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

CLASSES = ["navigation_failure", "element_identification_failure", "state_mismatch", "parameter_error",
           "permission_failure", "application_change", "timeout", "tool_failure", "incorrect_interpretation",
           "verification_failure"]


def classify(error_code: str | None, *, action: str | None = None, previously_succeeded: bool = False,
             verification_failed: bool = False, missing_params: bool = False) -> str:
    if verification_failed:
        return "verification_failure"
    if missing_params:
        return "parameter_error"
    c = error_code or ""
    if c in {"permission_denied", "approval_required", "forbidden"}:
        return "permission_failure"
    if c == "timeout":
        return "timeout"
    if c in {"element_not_found", "element_ambiguous"}:
        # a locator that worked in earlier runs but not now points at the application having changed
        return "application_change" if previously_succeeded else "element_identification_failure"
    if c == "assertion_failed":
        return "state_mismatch"
    if action == "navigate" or c == "navigation_error":
        return "navigation_failure"
    if c in {"browser_crashed", "tool_failure", "internal_error", "provider_error", "provider_unavailable", "rate_limited"}:
        return "tool_failure"
    if c == "incorrect_interpretation":
        return "incorrect_interpretation"
    return "tool_failure"


RETRYABLE_CLASSES = {"timeout", "tool_failure"}


@dataclass
class Cluster:
    skill: str
    step: str | None
    classification: str
    count: int
    task_ids: list[str]

    def to_dict(self) -> dict[str, Any]:
        from apppilot.learning.improvement import ADVICE
        return {**self.__dict__, "failed_step": self.step, "suggestion": ADVICE.get(self.classification, "")}


def cluster(records: Sequence[Any], min_count: int = 2) -> list[Cluster]:
    """Group failures by (skill, failed step, class). Recurring clusters trigger improvement proposals."""
    groups: dict[tuple[str, str | None, str], list[str]] = defaultdict(list)
    for r in records:
        if r.skill_slug:
            groups[(r.skill_slug, r.failed_step, r.classification)].append(r.task_id)
    out = [Cluster(k[0], k[1], k[2], len(v), v) for k, v in groups.items() if len(v) >= min_count]
    return sorted(out, key=lambda c: -c.count)


def summarize(records: Sequence[Any]) -> dict[str, int]:
    return dict(Counter(r.classification for r in records))
