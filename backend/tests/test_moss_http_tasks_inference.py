"""Moss Inference/Tasks adapters against a MOCK transport: documented request/response shapes, no network, no credits."""
import json

import httpx
import pytest

from apppilot.core.errors import ProviderUnavailable, ValidationFailed
from apppilot.execution.interfaces import ProviderStatus, TaskRequest
from apppilot.inference.moss import MossInferenceProvider
from apppilot.providers.moss_http import MossApiError, MossHttp
from apppilot.providers.moss_tasks import MossTasksProvider, public_url_or_raise

KEY = "moss_SECRETKEY123"


def http(handler, retries=2):
    return MossHttp("pid", KEY, transport=httpx.MockTransport(handler), max_retries=retries)


def task_json(status="queued", **kw):
    return {"id": "task_" + "a" * 32, "object": "task", "status": status, **kw}


@pytest.mark.asyncio
async def test_auth_header_and_inference_text_json_and_cost():
    seen = {}

    def h(req: httpx.Request):
        seen["auth"], seen["body"] = req.headers["authorization"], json.loads(req.content)
        return httpx.Response(200, json={"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"ok": true}'}]}],
                                         "usage": {"input_tokens": 1000, "output_tokens": 100, "input_tokens_details": {"cached_tokens": 200}}})
    p = MossInferenceProvider(http(h))
    r = await p.complete("sys", "hi", json_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]})
    assert seen["auth"] == f"Bearer pid:{KEY}" and seen["body"]["instructions"] == "sys" and seen["body"]["input"] == "hi"
    assert seen["body"]["text"]["format"]["type"] == "json_schema" and r.text == '{"ok": true}'
    assert r.usage.cost_usd == pytest.approx((800 * 0.25 + 200 * 0.03 + 100 * 1.75) / 1e6)


@pytest.mark.asyncio
async def test_inference_rejects_schema_violations_and_incomplete_and_wraps_errors():
    ok_body = lambda text: {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}  # noqa: E731
    with pytest.raises(ValidationFailed):
        await MossInferenceProvider(http(lambda r: httpx.Response(200, json=ok_body('{"ok": "yes"}')))).complete(
            "s", "p", json_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]})
    with pytest.raises(ProviderUnavailable, match="cut short"):
        await MossInferenceProvider(http(lambda r: httpx.Response(200, json={"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": []}))).complete("s", "p")
    err = httpx.Response(401, json={"error": {"message": f"bad key {KEY}", "type": "authentication_error"}}, headers={"x-moss-request-id": "req_1"})
    with pytest.raises(ProviderUnavailable) as ei:
        await MossInferenceProvider(http(lambda r: err)).complete("s", "p")
    assert KEY not in str(ei.value) and "req_1" in str(ei.value)


@pytest.mark.asyncio
async def test_retry_rules(monkeypatch):
    async def nosleep(_): return None
    monkeypatch.setattr("apppilot.providers.moss_http.asyncio.sleep", nosleep)
    calls = {"n": 0}

    def flaky(req):
        calls["n"] += 1
        return httpx.Response(503, json={"error": {"code": "server_overloaded"}}, headers={"retry-after": "1"}) if calls["n"] < 3 else httpx.Response(200, json={"ok": 1})
    assert (await http(flaky).request("GET", "/x")).json() == {"ok": 1} and calls["n"] == 3

    for code, status in (("usage_limit_exceeded", 429), ("failed_after_tool_call", 424)):
        calls["n"] = 0

        def no(req, code=code, status=status):
            calls["n"] += 1
            return httpx.Response(status, json={"error": {"code": code}})
        with pytest.raises(MossApiError) as ei:
            await http(no).request("GET", "/x")
        assert calls["n"] == 1 and ei.value.code == code  # never retried
    calls["n"] = 0

    def stop(req):
        calls["n"] += 1
        return httpx.Response(503, json={"error": {}}, headers={"x-should-retry": "false"})
    with pytest.raises(MossApiError):
        await http(stop).request("GET", "/x")
    assert calls["n"] == 1


def test_public_url_rules():
    assert public_url_or_raise("https://example.com/x")
    for bad in ("http://localhost:3000", "http://127.0.0.1:8000", "http://192.168.1.5", "http://10.0.0.2", "file:///etc/passwd", "ftp://example.com", "http://app.internal"):
        with pytest.raises(ValidationFailed):
            public_url_or_raise(bad)


@pytest.mark.asyncio
async def test_tasks_create_poll_complete_cost_and_limits():
    posted = {}

    def h(req: httpx.Request):
        if req.method == "POST":
            posted["body"], posted["idem"] = json.loads(req.content), req.headers.get("idempotency-key")
            return httpx.Response(202, json=task_json())
        return httpx.Response(200, json=task_json("completed", result={"output_text": "9-5", "output": {"opens": "9"}},
                                                  usage={"cost": {"total_usd": 0.0421}, "steps": 7, "model_calls": 5},
                                                  finished_at="2026-11-25T10:00:00Z", started_at="2026-11-25T09:59:00Z"))
    p = MossTasksProvider(http(h), poll_s=0.01, max_cost_usd=0.25)
    t = await p.create_task(TaskRequest(kind="goal", goal="Find opening hours", base_url="https://example.com", timeout_s=30, idempotency_key="k1"))
    assert t.status == ProviderStatus.QUEUED and posted["idem"] == "k1"
    assert posted["body"]["environment"] == {"type": "browser", "start_url": "https://example.com"}
    assert posted["body"]["limits"] == {"max_runtime_seconds": 60, "max_cost_usd": 0.25}  # clamped to the documented minimum
    assert "Do not log in" in posted["body"]["goal"] and posted["body"]["goal"].endswith("Find opening hours")
    done = await p.wait_for_completion(t.id, 5)
    assert done.status == ProviderStatus.SUCCEEDED and done.outputs == {"output_text": "9-5", "opens": "9"}
    assert done.cost and done.cost.amount == 0.0421 and done.cost.source == "moss" and done.ended_at


@pytest.mark.asyncio
async def test_tasks_failure_mapping_and_refusals():
    p = MossTasksProvider(http(lambda r: httpx.Response(200, json=task_json("failed", error={"code": "time_limit", "message": "too slow"}))))
    assert (await p.get_task("task_x")).status == ProviderStatus.TIMED_OUT
    p2 = MossTasksProvider(http(lambda r: httpx.Response(200, json=task_json("failed", error={"code": "budget_exceeded", "message": "m"}))))
    t = await p2.get_task("task_x")
    assert t.status == ProviderStatus.FAILED and t.error_code == "budget_exceeded" and "budget_exceeded" in (t.error or "")
    with pytest.raises(ValidationFailed):  # deterministic skills are never delegated to the agent
        await p.create_task(TaskRequest(kind="skill_run"))
    with pytest.raises(ValidationFailed):
        await p.create_task(TaskRequest(kind="goal", goal="x", base_url="http://localhost:3000"))
    p3 = MossTasksProvider(http(lambda r: httpx.Response(429, json={"error": {"code": "too_many_queued_tasks", "message": "full"}})))
    with pytest.raises(ProviderUnavailable, match="too_many_queued_tasks"):
        await p3.create_task(TaskRequest(kind="goal", goal="x"))
    assert (await MossTasksProvider(http(lambda r: httpx.Response(409, json={"error": {"code": "task_not_finished"}}))).get_artifacts("t")) == []
    assert MossTasksProvider(http(lambda r: httpx.Response(200))).capabilities.supports_goal_tasks and not MossTasksProvider.capabilities.supports_skill_runs


@pytest.mark.asyncio
async def test_post_timeout_is_not_retried_without_idempotency_key():
    import httpx

    from apppilot.providers.moss_http import MossApiError, MossHttp

    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise httpx.ReadTimeout("slow", request=request)

    h = MossHttp("p", "k", transport=httpx.MockTransport(handler))
    with pytest.raises(MossApiError):
        await h.request("POST", "/v1/tasks", json={})
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_quota_window_headers_hold_back_following_requests(monkeypatch):
    """Real Moss answers 429 / remaining=0 with x-ratelimit-reset-requests; later requests must wait instead of colliding again."""
    import apppilot.providers.moss_http as mh

    slept: list[float] = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(mh.asyncio, "sleep", fake_sleep)
    hits = {"n": 0}

    def handler(req):
        hits["n"] += 1
        h = {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "5s"}
        return httpx.Response(200, json={"ok": True}, headers=h)

    http = mh.MossHttp("p", "k", transport=httpx.MockTransport(handler))
    await http.request("POST", "/responses", json={})
    await http.request("POST", "/responses", json={})
    assert hits["n"] == 2 and slept and max(slept) >= 4.0
    await http.aclose()


@pytest.mark.asyncio
async def test_cancel_waits_for_the_final_state_instead_of_trusting_the_first_answer():
    """Real Moss answered a mid-run cancel with status RUNNING and became CANCELLED seconds later."""
    state = {"gets": 0}

    def h(req):
        if req.method == "POST":
            return httpx.Response(200, json=task_json("running"))
        state["gets"] += 1
        return httpx.Response(200, json=task_json("cancelled" if state["gets"] >= 2 else "running"))

    p = MossTasksProvider(http(h), poll_s=0.01)
    t = await p.cancel_task("task_" + "a" * 32)
    assert t.status.value == "CANCELLED" and state["gets"] == 2


@pytest.mark.asyncio
async def test_tasks_output_schema_is_sent_and_a_mismatch_is_not_success():
    sent: dict = {}

    def h(req):
        if req.method == "POST":
            sent.update(json.loads(req.content))
            return httpx.Response(202, json=task_json())
        return httpx.Response(200, json=task_json("completed", result={"output_text": "n/a", "output": None},
                                                  verification={"method": "output_schema", "passed": False, "problems": ["count is required"]}))

    p = MossTasksProvider(http(h), poll_s=0.01)
    schema = {"type": "object", "properties": {"count": {"type": "integer"}}, "required": ["count"]}
    t = await p.create_task(TaskRequest(kind="goal", goal="count", output_schema=schema))
    assert sent["output_schema"] == schema
    done = await p.wait_for_completion(t.id, 5)
    assert done.status == ProviderStatus.FAILED and done.error_code == "output_schema_mismatch"
    assert done.outputs["_schema_verification_failed"] == ["count is required"]
    with pytest.raises(ValidationFailed):
        await p.create_task(TaskRequest(kind="goal", goal="x", output_schema={"type": "array"}))


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_a_task_that_completes_after_an_accepted_cancel_is_not_reported_as_success(accepted):
    """Real Moss answered `cancel_requested: true`, ended "completed", and then read `cancel_requested: false`."""

    def h(req):
        if req.method == "POST":  # an already finished task is returned unchanged, without the flag
            return httpx.Response(200, json=task_json("running" if accepted else "completed", cancel_requested=accepted))
        return httpx.Response(200, json=task_json("completed", cancel_requested=False, result={"output_text": "10"}))

    p = MossTasksProvider(http(h), poll_s=0.01)
    task_id = "task_" + "a" * 32
    for t in (await p.cancel_task(task_id), await p.get_task(task_id)):
        if accepted:
            assert t.status == ProviderStatus.CANCELLED and t.error_code == "completed_after_cancel"
        else:
            assert t.status == ProviderStatus.SUCCEEDED and t.error_code is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "remembered"), [(None, True), (503, True), (404, False)])
async def test_a_cancel_whose_reply_is_lost_is_still_remembered(status, remembered):
    def h(req):
        if req.method == "POST":
            if status is None:
                raise httpx.ReadTimeout("reply lost")
            return httpx.Response(status, json={"error": {"message": "x", "code": "x"}})
        return httpx.Response(200, json=task_json("completed", result={"output_text": "10"}))

    p = MossTasksProvider(http(h, retries=0), poll_s=0.01)
    task_id = "task_" + "a" * 32
    with pytest.raises(ProviderUnavailable):
        await p.cancel_task(task_id)
    assert ((await p.get_task(task_id)).error_code == "completed_after_cancel") is remembered


@pytest.mark.asyncio
async def test_responses_calls_send_no_idempotency_key_and_are_not_resent_after_a_timeout():
    """Moss documents Idempotency-Key for /v1/tasks only, so a /responses POST that may have been billed is not sent twice."""
    seen: list[httpx.Request] = []

    def h(req: httpx.Request):
        seen.append(req)
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(ProviderUnavailable):
        await MossInferenceProvider(http(h)).complete("s", "p")
    assert len(seen) == 1 and "idempotency-key" not in seen[0].headers


@pytest.mark.asyncio
async def test_unreadable_schema_reply_is_a_validation_failure():
    reply = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "not json"}]}]}
    with pytest.raises(ValidationFailed):
        await MossInferenceProvider(http(lambda r: httpx.Response(200, json=reply))).complete("s", "p", json_schema={"type": "object"})


@pytest.mark.asyncio
async def test_reply_cache_can_be_switched_off_for_repeated_measurements():
    """Moss answers a repeated request from its reply cache with no model call, so experiments must be able to opt out."""
    seen: list[str | None] = []
    reply = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "OK"}]}], "usage": {"input_tokens": 3, "output_tokens": 1}}

    def h(req: httpx.Request):
        seen.append(req.headers.get("x-moss-cache"))
        return httpx.Response(200, json=reply)

    await MossInferenceProvider(http(h)).complete("s", "p")
    await MossInferenceProvider(http(h), reply_cache=False).complete("s", "p")
    assert seen == [None, "off"]
