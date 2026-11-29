"""Minimal HTTP client for Moss Inference (https://inference.moss.dev/v1), written from the public API reference.

Auth: `Authorization: Bearer <project_id>:<project_key>`. Retries follow the documented rules: connection failures and
408/409/429/5xx are retried (default 2 times), waiting `Retry-After` when it is <= 60 s; `x-should-retry: false` and
424 `failed_after_tool_call` are never retried. The key is never logged or placed in an error message.

Retry safety: a POST that timed out or got a 5xx may already have been accepted (and billed), so it is only sent again
when it carries an `Idempotency-Key`, or when the server says `x-should-retry: true`. A 429 or a failed connection is
retried either way. Moss documents the key for `/v1/tasks` only, so only the Tasks adapter sends one.
Not retrying queue-full, out-of-credit and not-finished errors is AppPilot's own choice, not a documented Moss rule.
"""
from __future__ import annotations

import asyncio
import contextlib
import random
import re
import time
from collections import deque
from typing import Any

import httpx

from apppilot.core.errors import AppPilotError, BudgetExceeded, NotFound, ProviderUnavailable, TooManyRequests, ValidationFailed

BASE_URL = "https://inference.moss.dev/v1"
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504}
NO_RETRY_CODES = {"usage_limit_exceeded", "task_not_finished", "too_many_queued_tasks"}  # out of credit / queue full / not finished yet


class MossApiError(Exception):
    """A failed Moss call. `status` is None for connection/timeout errors."""

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None, type_: str | None = None,
                 request_id: str | None = None, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.type, self.request_id, self.retry_after = status, code, type_, request_id, retry_after

    @property
    def message(self) -> str:
        """The scrubbed failure message (never the key or the project id)."""
        return str(self)

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "code": self.code, "type": self.type, "request_id": self.request_id, "message": str(self)}


class MossHttp:
    def __init__(self, project_id: str, project_key: str, *, base_url: str = BASE_URL, timeout_s: float = 60.0,
                 max_retries: int = 2, max_concurrency: int = 6, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._key, self._pid = project_key, project_id
        self.max_retries = max_retries
        self._pause_until = 0.0  # monotonic time before which no request is sent (shared quota window)
        self._slots = asyncio.Semaphore(max_concurrency)  # live run: 30 parallel calls drew 25 x 429; cap in-flight requests client-side
        self.calls: deque[dict[str, Any]] = deque(maxlen=200)  # one metadata record per HTTP response (status, request id): for run logs, never bodies
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout_s, transport=transport,
                                         headers={"Authorization": f"Bearer {project_id}:{project_key}", "User-Agent": "apppilot"})

    async def aclose(self) -> None:
        await self._client.aclose()

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "***").replace(self._pid, "***")

    async def request(self, method: str, path: str, *, json: Any = None, headers: dict[str, str] | None = None,
                      idempotency_key: str | None = None) -> httpx.Response:
        hdrs = dict(headers or {})
        key = idempotency_key or hdrs.get("Idempotency-Key")
        if idempotency_key:
            hdrs["Idempotency-Key"] = idempotency_key
        attempt = 0
        while True:
            try:
                async with self._slots:
                    wait = self._pause_until - time.monotonic()
                    if wait > 0:
                        await asyncio.sleep(wait + random.random() * 0.5)
                    r = await self._client.request(method, path, json=json, headers=hdrs)
            except httpx.TimeoutException as e:
                # A POST that timed out may already have been accepted (and billed); re-sending could start a second paid task.
                if attempt >= self.max_retries or (method.upper() == "POST" and not key):
                    raise MossApiError("request timed out", type_="timeout") from e
                attempt += 1
                await asyncio.sleep(min(2 ** attempt * 0.5, 5))
                continue
            except httpx.HTTPError as e:
                unsafe = method.upper() == "POST" and not key and not isinstance(e, httpx.ConnectError)
                if attempt >= self.max_retries or unsafe:  # the request may have reached the server before the connection broke
                    raise MossApiError(f"could not reach Moss ({type(e).__name__})", type_="connection_error") from e
                attempt += 1
                await asyncio.sleep(min(2 ** attempt * 0.5, 5))
                continue
            self.calls.append({"method": method.upper(), "path": path, "status": r.status_code, "request_id": r.headers.get("x-moss-request-id"),
                               "retry_after": r.headers.get("retry-after"), "should_retry": r.headers.get("x-should-retry")})
            self._note_quota(r)
            if r.status_code < 400:
                return r
            err = self._to_error(r)
            retry_header = r.headers.get("x-should-retry")
            should = retry_header == "true" or (retry_header != "false" and r.status_code in RETRY_STATUS and err.code != "failed_after_tool_call")
            # Out-of-credits, queue-full and "not finished yet" are not transient within a retry window.
            if err.code in NO_RETRY_CODES or (err.code == "task_not_finished" and r.status_code == 409):
                should = False
            if should and attempt < self.max_retries and not (method.upper() == "POST" and not key and r.status_code >= 500 and retry_header != "true") and (err.retry_after is None or err.retry_after <= 60):
                attempt += 1
                backoff = err.retry_after if err.retry_after is not None else min(2 ** attempt * 0.5, 5)
                await asyncio.sleep(backoff * (1 + random.random()) if err.retry_after is None else backoff)  # jitter only computed backoff
                continue
            raise err

    def _note_quota(self, r: httpx.Response) -> None:
        """Share the server's request-quota window across callers: when it says 0 requests remain (or answers 429), hold new requests until it resets."""
        if r.headers.get("x-ratelimit-remaining-requests") != "0" and r.status_code != 429:
            return
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)(ms|s)\s*", r.headers.get("x-ratelimit-reset-requests", ""))
        secs = float(m.group(1)) / (1000 if m.group(2) == "ms" else 1) if m else 0.0
        with contextlib.suppress(ValueError):
            secs = max(secs, float(r.headers.get("retry-after", 0)))
        if 0 < secs <= 60:
            self._pause_until = max(self._pause_until, time.monotonic() + secs)

    def _to_error(self, r: httpx.Response) -> MossApiError:
        body: Any = {}
        with contextlib.suppress(ValueError):
            body = r.json()
        e = body.get("error", {}) if isinstance(body, dict) else {}
        e = e if isinstance(e, dict) else {}
        ra = r.headers.get("retry-after")
        try:
            retry_after = float(ra) if ra else None
        except ValueError:
            retry_after = None
        msg = self._scrub(str(e.get("message") or f"HTTP {r.status_code}"))[:500]
        return MossApiError(msg, status=r.status_code, code=e.get("code"), type_=e.get("type"),
                            request_id=r.headers.get("x-moss-request-id") or e.get("request_id"), retry_after=retry_after)


def map_moss_error(e: MossApiError) -> AppPilotError:
    """Map a Moss upstream error to the closest AppPilot error so clients see retryability, not a flat 502.

    429 (rate limit / queue full) is retryable-but-slowing → TooManyRequests; auth and other upstream faults are
    provider-level; a malformed/unsatisfiable request is a validation failure; unknown → provider unavailable.
    """
    req = f" (request_id={e.request_id})" if e.request_id else ""
    if e.status == 429 or e.code in {"rate_limit_exceeded", "too_many_queued_tasks", "quota_exceeded"} or (e.type or "").endswith("rate_limit"):
        return TooManyRequests(f"Moss rate limit hit: {e.message} (code={e.code or 'unknown'}){req}")
    if e.status in {401, 403}:
        return ProviderUnavailable(f"Moss authentication/permission error: {e.message}{req}")
    if e.status == 402 or e.code == "budget_exceeded":
        return BudgetExceeded(f"Moss budget exceeded: {e.message}{req}")
    if e.status == 404:
        return NotFound(f"Moss resource not found: {e.message}{req}")
    if e.status is not None and 400 <= e.status < 500 and e.status not in {401, 403, 404}:
        return ValidationFailed(f"Moss rejected the request: {e.message}{req}")
    return ProviderUnavailable(f"Moss request failed: {e.message}{req}")
