"""Single implementation of each primitive action (used by runner, guided demo and agent loop)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from apppilot.core.errors import AppPilotError
from apppilot.core.util import url_pattern_matches
from apppilot.observation.browser import BrowserSession
from apppilot.skills.spec import Action, Target


class AssertionFailed(AppPilotError):
    code, status = "assertion_failed", 422


@dataclass
class Outcome:
    output: Any | None = None


async def perform(
    session: BrowserSession, action: Action, target: Target | None, value: str | None,
    *, base_url: str = "", timeout_ms: int = 4000,
) -> Outcome:
    match action:
        case Action.NAVIGATE:
            assert value is not None
            url = value if re.match(r"^https?://", value) else base_url.rstrip("/") + "/" + value.lstrip("/")
            await session.goto(url, timeout_ms=max(timeout_ms, 15000))
        case Action.INSPECT_PAGE:
            await session.observe(aria=True)
        case Action.CLICK:
            assert target is not None
            await session.click(target, timeout_ms)
        case Action.FILL:
            assert target is not None and value is not None
            await session.fill(target, value, timeout_ms)
        case Action.SELECT:
            assert target is not None and value is not None
            await session.select(target, value, timeout_ms)
        case Action.PRESS:
            assert value is not None
            await session.press(value)
        case Action.WAIT_FOR:
            await session.wait_for(target, value, timeout_ms)
        case Action.EXTRACT_TEXT:
            assert target is not None
            return Outcome(await session.text_of(target, timeout_ms))
        case Action.EXTRACT_TABLE:
            assert target is not None
            return Outcome(await session.table_of(target, timeout_ms))
        case Action.ASSERT_TEXT:
            assert value is not None
            body = await session.body_text(20000)
            if target is not None:
                body = await session.text_of(target, timeout_ms)
            if value not in body:
                raise AssertionFailed(f"expected text not present: {value!r}")
        case Action.ASSERT_URL:
            assert value is not None
            url = await session.url()
            if not url_pattern_matches(value, url):
                raise AssertionFailed(f"url {url!r} does not match {value!r}")
    return Outcome()
