"""Moss Tasks execution provider (POST /v1/tasks): a Moss-hosted agent works toward a natural-language GOAL in a cloud browser.

This is a different kind of provider from Playwright: it does not replay a skill, it runs an autonomous agent
(`supports_goal_tasks`). Consequences, all enforced here:
* `skill_run` requests are refused: AppPilot's deterministic, step-gated skills are not delegated to an agent.
* The agent runs in Moss's cloud, so the start URL must be a public http(s) address; localhost/private hosts are refused.
* A Moss "completed" is provider-reported only (ProviderStatus.SUCCEEDED). The caller must still verify independently.
* Cost is reported only from Moss's own `usage.cost`; every task carries `limits` (runtime, and a USD cap that Moss documents as covering model calls only, so treat it as a soft bound on total spend).
* An answer that fails the requested `output_schema` is reported as FAILED, although Moss still says "completed".
* A task we asked Moss to cancel is never reported as SUCCEEDED. Live test (2026-11-26, one goal on moss-balanced): 4 of 9
  cancels answered `cancel_requested: true` and the task still ended "completed"; every finished task then read
  `cancel_requested: false`, so this adapter remembers the request itself (in memory, for the life of the process).
"""
from __future__ import annotations

import asyncio
import ipaddress
import time
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from apppilot.core.errors import ProviderUnavailable, ValidationFailed
from apppilot.execution.interfaces import (
    TERMINAL,
    Cost,
    ProviderCapabilities,
    ProviderStatus,
    ProviderTask,
    TaskRequest,
)
from apppilot.providers.moss_http import MossApiError, MossHttp, map_moss_error
from apppilot.traces.schema import Trace

STATUS = {"queued": ProviderStatus.QUEUED, "running": ProviderStatus.RUNNING, "completed": ProviderStatus.SUCCEEDED,
          "failed": ProviderStatus.FAILED, "cancelled": ProviderStatus.CANCELLED}
GOAL_MAX_CHARS = 20_000
SAFETY_PREAMBLE = ("Work only on the site the task starts from. Do not log in, purchase, delete, send messages or submit forms "
                   "unless the goal explicitly asks for that exact action. If anything is ambiguous, stop and report instead of guessing.\n\nGoal: ")


def public_url_or_raise(url: str) -> str:
    u = urlparse(url)
    if u.scheme not in {"http", "https"} or not u.hostname:
        raise ValidationFailed("Moss cloud browser needs an http(s) start URL")
    host = u.hostname.lower()
    private = host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".corp")) or "." not in host or u.username is not None
    try:
        ip = ipaddress.ip_address(host)
        private = private or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified
    except ValueError:
        if host.replace(".", "").isdigit() or host.startswith("0x"):  # short/decimal/hex IPv4 forms such as 127.1 or 0x7f000001
            private = True
    if private:
        raise ValidationFailed("The Moss cloud browser cannot reach local or private addresses; expose the app on a public URL first")
    return url


class MossTasksProvider:
    name = "moss"
    capabilities = ProviderCapabilities(supports_cancel=True, supports_trace=False, supports_artifacts=True, supports_resume=False,
                                        supports_skill_runs=False, supports_goal_tasks=True, reports_cost=True, is_mock=False)

    def __init__(self, http: MossHttp, *, model: str = "moss-balanced", max_cost_usd: float = 0.5, poll_s: float = 3.0) -> None:
        self.http, self.model, self.max_cost_usd, self.poll_s = http, model, max_cost_usd, poll_s
        self._cache: dict[str, ProviderTask] = {}
        self._cancel_accepted: set[str] = set()

    def _build_body(self, request: TaskRequest) -> dict[str, Any]:
        if request.kind != "goal" or not request.goal:
            raise ValidationFailed("Moss Tasks runs goal tasks only; skill replays stay on the deterministic provider")
        goal = SAFETY_PREAMBLE + request.goal
        if len(goal) > GOAL_MAX_CHARS:
            raise ValidationFailed(f"goal is longer than {GOAL_MAX_CHARS} characters")
        env: dict[str, Any] = {"type": "browser"}
        if request.base_url:
            env["start_url"] = public_url_or_raise(request.base_url)
        body: dict[str, Any] = {"goal": goal, "environment": env, "model": self.model,
                                "limits": {"max_runtime_seconds": max(60, min(int(request.timeout_s), 7200)), "max_cost_usd": max(0.01, min(self.max_cost_usd, 50))}}
        if request.output_schema is not None:
            if request.output_schema.get("type") != "object":
                raise ValidationFailed('output_schema must describe one JSON object ("type": "object")')
            body["output_schema"] = request.output_schema
        return body

    async def create_task(self, request: TaskRequest) -> ProviderTask:
        body = self._build_body(request)
        # Always send a key: a retried POST after a timeout must not create (and bill) a second task.
        try:
            r = await self.http.request("POST", "/tasks", json=body, idempotency_key=request.idempotency_key or f"apppilot-task-{uuid.uuid4()}")
        except MossApiError as e:
            raise map_moss_error(e) from e
        t = self._to_task(r.json())
        self._cache[t.id] = t
        return t

    async def get_task(self, task_id: str) -> ProviderTask:
        try:
            r = await self.http.request("GET", f"/tasks/{task_id}")
        except MossApiError as e:
            raise map_moss_error(e) from e
        t = self._to_task(r.json())
        self._cache[t.id] = t
        return t

    async def wait_for_completion(self, task_id: str, timeout_s: float | None = None) -> ProviderTask:
        deadline = time.monotonic() + (timeout_s if timeout_s is not None else 7300)
        while True:
            t = await self.get_task(task_id)
            if t.status in TERMINAL:
                return t
            if time.monotonic() >= deadline:
                return t  # caller decides; the task keeps running on Moss until its own limits end it
            await asyncio.sleep(self.poll_s)

    async def cancel_task(self, task_id: str) -> ProviderTask:
        # Recorded before sending: Moss may accept even if the reply is lost, and a poll may run while the request is in flight.
        self._cancel_accepted.add(task_id)
        try:
            r = await self.http.request("POST", f"/tasks/{task_id}/cancel")
        except MossApiError as e:
            if e.status is not None and 400 <= e.status < 500:  # definitely refused: forget the cancel request
                self._cancel_accepted.discard(task_id)
            raise ProviderUnavailable(f"Moss task cancel failed: {e.message} (code={e.code or 'unknown'})") from e
        reply = r.json()
        if reply.get("cancel_requested") is not True:  # e.g. the task had already finished: its result stands
            self._cancel_accepted.discard(task_id)
        task = self._to_task(reply)
        # Live run (2026-11-25): cancelling a RUNNING task answered 200 with status RUNNING; it became CANCELLED about 5 s later
        # (and was still billed for the work done). So confirm the final state instead of reporting the first answer as cancelled.
        for _ in range(12):  # the slowest observed cancel took about 15 s to end
            if task.status in TERMINAL:
                break
            await asyncio.sleep(min(self.poll_s, 2.0))
            task = await self.get_task(task_id)
        return task

    async def get_trace(self, task_id: str) -> Trace | None:
        return None  # Moss exposes screenshots/files, not a replayable AppPilot trace

    async def get_artifacts(self, task_id: str) -> list[str]:
        try:
            r = await self.http.request("GET", f"/tasks/{task_id}/files")
            data = r.json()
        except (MossApiError, ValueError):
            return []  # 409 until finished, 410 after 7 days; a malformed reply also degrades
        rows = data.get("data") if isinstance(data, dict) else None
        out: list[str] = []
        if isinstance(rows, list):
            out = [str(f.get("path")) for f in rows if isinstance(f, dict) and f.get("path")]
        return out

    def _to_task(self, d: dict[str, Any]) -> ProviderTask:
        """Parse defensively: an unexpected Moss payload must degrade, not crash the poll/cancel path."""
        if not isinstance(d, dict):
            raise ValidationFailed("Moss task reply was not a JSON object")
        status = STATUS.get(str(d.get("status")), ProviderStatus.RUNNING)  # unknown = keep waiting/cancellable, never "terminal"
        err = d.get("error") or {}
        code = err.get("code") if isinstance(err, dict) else None
        if status == ProviderStatus.FAILED and code == "time_limit":
            status = ProviderStatus.TIMED_OUT
        res = d.get("result") or {}
        outputs: dict[str, Any] = {}
        if isinstance(res, dict):
            if res.get("output_text") is not None:
                outputs["output_text"] = res["output_text"]
            if isinstance(res.get("output"), dict):
                outputs.update(res["output"])
        usage = d.get("usage") or {}
        cost_obj = usage.get("cost") or {}
        total = cost_obj.get("total_usd") if isinstance(cost_obj, dict) else None
        cost = Cost(amount=float(total), source="moss", units={k: float(v) for k, v in {
            "model_calls": usage.get("model_calls"), "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
            "steps": usage.get("steps"), "browser_seconds": usage.get("browser_seconds")}.items() if isinstance(v, int | float)}) if total is not None else None
        def ts(k: str) -> datetime | None:
            v = d.get(k)
            try:
                return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(UTC) if v else None
            except ValueError:
                return None
        verification = d.get("verification") or {}
        message = f"{code}: {err.get('message')}" if code else None
        if isinstance(verification, dict) and verification.get("passed") is False:
            outputs["_schema_verification_failed"] = verification.get("problems")
            if status == ProviderStatus.SUCCEEDED:
                status, code = ProviderStatus.FAILED, "output_schema_mismatch"
                message = "output_schema_mismatch: the answer does not match the requested schema"
        if status in {ProviderStatus.SUCCEEDED, ProviderStatus.FAILED} and str(d.get("id")) in self._cancel_accepted:
            status, code = ProviderStatus.CANCELLED, "completed_after_cancel" if str(d.get("status")) == "completed" else code
            if code == "completed_after_cancel":
                message = "completed_after_cancel: a cancel was sent and the task still completed; do not act on its answer"
        return ProviderTask(id=str(d.get("id")), provider=self.name, status=status, outputs=outputs,
                            error=message, error_code=code, cost=cost,
                            started_at=ts("started_at"), ended_at=ts("finished_at"))
