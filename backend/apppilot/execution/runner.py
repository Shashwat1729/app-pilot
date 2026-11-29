"""Deterministic skill step interpreter with approval enforcement, bounded retries, checkpoints."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from apppilot.core.errors import AppPilotError, ApprovalRequired, PermissionDenied
from apppilot.core.redaction import REDACTED, is_sensitive_key
from apppilot.core.util import new_id, url_pattern_matches
from apppilot.execution.interfaces import StepResult
from apppilot.observation.actions import perform
from apppilot.observation.browser import BrowserSession, ElementAmbiguous, ElementNotFound
from apppilot.security.permissions import always_needs_approval
from apppilot.skills.spec import Action, Skill, Step, referenced_templates, render_target, render_template
from apppilot.traces.schema import ActionRecord, ActionResult, Trace, TraceEvent

EventSink = Callable[[str, dict[str, Any]], Awaitable[None]]
RETRYABLE = (ElementNotFound,)


class Cancelled(Exception):
    pass


class RunFailure(Exception):
    def __init__(self, step_id: str, err: AppPilotError | Exception) -> None:
        super().__init__(str(err))
        self.step_id = step_id
        self.error = err
        self.code = getattr(err, "code", "tool_failure")


def host_allowed(url: str, allowed: list[str]) -> bool:
    parts = urlparse(url)
    if parts.scheme not in {"http", "https"}:  # file://127.0.0.1/... has an allowed host name but reads the local disk
        return False
    host = parts.hostname or ""
    return bool(allowed) and any(host == a or host.endswith("." + a) for a in allowed)


class SkillRunner:
    def __init__(
        self, session: BrowserSession, skill: Skill, inputs: dict[str, Any], *,
        base_url: str = "", allowed_hosts: list[str] | None = None,
        approved_step_ids: set[str] | None = None, cancel_event: asyncio.Event | None = None,
        sink: EventSink | None = None, default_timeout_ms: int = 4000,
        shots_dir: Path | None = None, capture_all: bool = False, max_steps: int = 200,
        skip_until: str | None = None,
    ) -> None:
        self.s, self.skill, self.ctx = session, skill, dict(inputs)
        self.base_url, self.allowed = base_url, allowed_hosts or []
        self.approved = approved_step_ids or set()
        self.cancel = cancel_event or asyncio.Event()
        self.sink = sink
        self.timeout = default_timeout_ms
        self.shots_dir, self.capture_all, self.max_steps = shots_dir, capture_all, max_steps
        self.skip_until = skip_until
        self.results: list[StepResult] = []
        self.outputs: dict[str, Any] = {}
        self.trace = Trace(id=new_id("tr_"), source="execution", application=None, intent=skill.name)
        self.last_started: str | None = None

    async def _emit(self, kind: str, data: dict[str, Any]) -> None:
        if self.sink:
            await self.sink(kind, data)

    def _check_gate(self, step: Step) -> None:
        if always_needs_approval(step) and step.id not in self.approved:
            raise ApprovalRequired(f"step '{step.id}' is {step.risk.value}/irreversible and was not approved",
                                   details={"step_id": step.id})
        if step.action == Action.NAVIGATE and step.value is not None:
            url = render_template(step.value, self.ctx)
            full = url if url.startswith("http") else self.base_url.rstrip("/") + "/" + url.lstrip("/")
            if not host_allowed(full, self.allowed):
                raise PermissionDenied(f"navigation to {urlparse(full).hostname} is outside allowed domains")

    async def run(self) -> dict[str, Any]:
        steps = self.skill.execution.steps
        skipping = self.skip_until is not None
        for n, step in enumerate(steps):
            if skipping:
                if step.id == self.skip_until:
                    skipping = False
                else:
                    continue
            if n >= self.max_steps:
                raise RunFailure(step.id, AppPilotError("max steps exceeded"))
            if self.cancel.is_set():
                raise Cancelled()
            await self._run_step(step)
        for name, val in self.outputs.items():
            self.ctx[name] = val
        return self.outputs

    async def _run_step(self, step: Step) -> None:
        try:
            self._check_gate(step)
        except (ApprovalRequired, PermissionDenied) as e:
            self.results.append(StepResult(step_id=step.id, action=step.action.value, status="blocked",
                                           error=e.message, error_code=e.code, irreversible=step.irreversible))
            await self._emit("step_blocked", {"step_id": step.id, "code": e.code})
            raise RunFailure(step.id, e) from e

        max_attempts = 1 if step.irreversible else 1 + self.skill.recovery.max_step_retries
        t_all = time.monotonic()
        started = datetime.now(UTC)
        self.last_started = step.id
        await self._emit("step_started", {"step_id": step.id, "action": step.action.value, "irreversible": step.irreversible})
        last_err: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            if self.cancel.is_set():
                raise Cancelled()
            try:
                target = render_target(step.target, self.ctx) if step.target else None
                value = render_template(step.value, self.ctx) if step.value is not None else None
                to = step.timeout_ms or self.timeout
                outcome = await perform(self.s, step.action, target, value, base_url=self.base_url, timeout_ms=to)
                if step.output is not None:
                    self.outputs[step.output] = outcome.output
                    self.ctx[step.output] = outcome.output
                url = await self.s.url()
                if not host_allowed(url, self.allowed) and url != "about:blank":
                    raise PermissionDenied(f"page ended on disallowed host: {urlparse(url).hostname}")
                await self._postcondition(step, url, to)
                shot = None
                if self.shots_dir and (self.capture_all or step.action in {Action.CLICK, Action.SELECT, Action.FILL}):
                    shot = str(self.shots_dir / f"{step.id}.png")
                    await self.s.observe(aria=False, screenshot_to=Path(shot))
                dur = int((time.monotonic() - t_all) * 1000)
                self.results.append(StepResult(step_id=step.id, action=step.action.value, status="ok", attempts=attempt,
                                               started_at=started, duration_ms=dur, url=url, screenshot=shot,
                                               output=_preview(step, outcome.output), irreversible=step.irreversible))
                self._trace(step, target, value, ok=True, dur=dur)
                await self._emit("step_finished", {"step_id": step.id, "status": "ok", "attempts": attempt})
                return
            except (ElementNotFound, ElementAmbiguous) as e:
                last_err = e
                if attempt < max_attempts and isinstance(e, RETRYABLE):
                    await asyncio.sleep(0.3)
                    continue
                break
            except (AppPilotError, AssertionError) as e:
                last_err = e
                break
        assert last_err is not None
        shot = None
        if self.shots_dir:
            try:
                shot = str(self.shots_dir / f"{step.id}-failure.png")
                await self.s.observe(aria=False, screenshot_to=Path(shot))
            except Exception:  # noqa: BLE001 - failure screenshot is best-effort; original error is reported
                shot = None
        code = getattr(last_err, "code", "tool_failure")
        self.results.append(StepResult(step_id=step.id, action=step.action.value, status="failed", attempts=max_attempts,
                                       started_at=started, error=str(last_err), error_code=code, screenshot=shot,
                                       irreversible=step.irreversible))
        self._trace(step, None, None, ok=False, dur=0, err=str(last_err))
        await self._emit("step_finished", {"step_id": step.id, "status": "failed", "code": code})
        raise RunFailure(step.id, last_err if isinstance(last_err, AppPilotError) else AppPilotError(str(last_err)))

    async def _postcondition(self, step: Step, url: str, timeout_ms: int) -> None:
        """Run-time guard declared by the skill: the step is only 'ok' if its postcondition holds right after it.
        (Final verification is still done independently afterwards.) Supported kinds: url_matches, text_contains."""
        pc = step.postcondition
        if pc is None:
            return
        params = {k: render_template(v, self.ctx) if isinstance(v, str) else v for k, v in pc.params.items()}
        if pc.kind == "url_matches":
            pat = str(params.get("pattern", ""))
            if not pat or not url_pattern_matches(pat, url):
                raise AssertionError(f"postcondition failed: url {url!r} does not match {pat!r}")
        elif pc.kind == "text_contains":
            val = str(params.get("value", ""))
            if not val.strip():
                raise AssertionError("postcondition has no text to look for")
            try:
                await self.s.wait_for(None, val, timeout_ms)
            except Exception as e:  # noqa: BLE001
                raise AssertionError(f"postcondition failed: page does not contain {val!r}") from e

    def _trace(self, step: Step, target: Any, value: str | None, *, ok: bool, dur: int, err: str | None = None) -> None:
        secret_inputs = {i.name for i in self.skill.inputs if i.sensitive}
        sensitive = bool(
            (step.target and any(is_sensitive_key(x) for x in (step.target.name, step.target.label) if x))
            or (secret_inputs and referenced_templates(step.value or "") & secret_inputs))
        self.trace.events.append(TraceEvent(
            id=new_id("ev_"), seq=len(self.trace.events),
            action=ActionRecord(type=step.action, target=target, value=REDACTED if sensitive else value, value_redacted=sensitive),
            result=ActionResult(success=ok, error=err, duration_ms=dur),
        ))


def _preview(step: Step, out: Any) -> Any:
    if out is None:
        return None
    s = str(out)
    return out if len(s) < 400 else s[:400] + "…"
