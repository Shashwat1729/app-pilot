"""Structured logging with secret redaction."""
from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from apppilot.core.redaction import redact_value


def _redact_processor(_: Any, __: str, event: dict[str, Any]) -> dict[str, Any]:
    return {k: redact_value(k, v) for k, v in event.items()}


def configure_logging(level: str = "INFO", json: bool = False) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    renderer = structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _redact_processor,  # type: ignore[list-item]
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str = "apppilot") -> Any:
    return structlog.get_logger(name)
