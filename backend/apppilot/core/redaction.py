"""Redaction of secrets/sensitive fields. Applied to traces, logs, audit entries."""
from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|api[_-]?key|authorization|cookie|session|credential|ssn|card|cvv|otp)",
    re.I,
)
_VALUE_PATTERNS = [
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-:~+/=]{8,}", re.I),  # ":" covers `project_id:project_key`
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}"),  # JWT
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),  # GitHub tokens
    re.compile(r"\bmoss_(?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9_\-]{12,}"),  # Moss keys; the digit keeps names like moss_router
    re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])"),  # card-like numbers, not the tail of a date next to another number
]


def is_sensitive_key(key: str) -> bool:
    return bool(_SENSITIVE_KEY.search(key))


# `password: hunter2`, `api_key=...` in free text: keep the label, drop the value
_ASSIGNMENT = re.compile(
    r"(\b(?:password|passwd|pwd|secret|token|api[_-]?key|project[_-]?key)\b\s*[:=]\s*)(?!\[REDACTED\])(\"[^\"]*\"|'[^']*'|[^\s&;,\"']+)", re.I)


def redact_text(text: str) -> str:
    text = _ASSIGNMENT.sub(lambda m: m.group(1) + REDACTED, text)
    for p in _VALUE_PATTERNS:
        text = p.sub(REDACTED, text)
    return text


def redact_value(key: str, value: Any) -> Any:
    if is_sensitive_key(key):
        return REDACTED
    return redact_deep(value)


def redact_deep(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_deep(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value
