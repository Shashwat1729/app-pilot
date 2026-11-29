"""Structured errors with stable machine-readable codes."""
from __future__ import annotations

from typing import Any


class AppPilotError(Exception):
    code = "internal_error"
    status = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}


class NotFound(AppPilotError):
    code, status = "not_found", 404


class Conflict(AppPilotError):
    code, status = "conflict", 409


class ValidationFailed(AppPilotError):
    code, status = "validation_failed", 422


class Unauthorized(AppPilotError):
    code, status = "unauthorized", 401


class Forbidden(AppPilotError):
    code, status = "forbidden", 403


class PermissionDenied(Forbidden):
    code = "permission_denied"


class ApprovalRequired(AppPilotError):
    code, status = "approval_required", 409


class InvalidTransition(Conflict):
    code = "invalid_transition"


class ProviderError(AppPilotError):
    code, status = "provider_error", 502


class ProviderUnavailable(ProviderError):
    code = "provider_unavailable"


class RateLimited(ProviderUnavailable):
    code, status = "rate_limited", 429


class TooManyRequests(RateLimited):
    """An upstream HTTP 429: provider rate limit, task-queue full or quota spent. Provider-level and retryable."""


class BudgetExceeded(AppPilotError):
    code, status = "budget_exceeded", 402


class IntegrityError(AppPilotError):
    code, status = "integrity_error", 422
