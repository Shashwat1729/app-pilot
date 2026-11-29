"""Skill routing through Moss function tools, against a MOCK transport (no network, no credits)."""
import json
from datetime import date

import httpx
import pytest

from apppilot.core.errors import ProviderUnavailable
from apppilot.inference.moss_prices import estimate_cost
from apppilot.inference.moss_router import MAX_TOOLS, MossSkillRouter, ground_args, tool_for
from apppilot.providers.moss_http import MossHttp
from apppilot.skills.params import resolve
from apppilot.skills.spec import InputSpec
from tests.test_matching_params import mk


def skill():
    return mk("process-enquiry", "Process customer enquiry", "Categorise an enquiry and set its status", inputs=[
        InputSpec(name="customer_name"), InputSpec(name="status", type="enum", enum=["Pending", "Resolved"]),
        InputSpec(name="amount", type="number", required=False), InputSpec(name="since", type="date", required=False),
        InputSpec(name="password", sensitive=True, required=False)])


def router(reply, seen=None, status=200):
    def handler(req: httpx.Request):
        if seen is not None:
            seen.update(json.loads(req.content))
        return httpx.Response(status, json=reply, headers={"x-moss-request-id": "req_9"})
    return MossSkillRouter(MossHttp("pid", "moss_k", transport=httpx.MockTransport(handler), max_retries=0))


def call(name, **args):
    return {"type": "function_call", "name": name, "arguments": json.dumps(args), "call_id": "c1"}


def reply(*items):
    return {"status": "completed", "output": list(items), "usage": {"input_tokens": 1000, "output_tokens": 100}}


def test_sensitive_inputs_are_never_offered_to_the_model():
    props = tool_for("process-enquiry", skill())["parameters"]["properties"]
    assert "password" not in props and props["status"]["enum"] == ["Pending", "Resolved"]


def test_arguments_must_be_stated_in_the_request():
    kept, rejected = ground_args(skill(), {"customer_name": "Mei Chen", "status": "resolved", "amount": 42, "since": "2025-03-14",
                                           "invented": "x", "password": "hunter2"},
                                 "close mei  chen's ticket from yesterday", date(2025, 3, 15))
    assert kept == {"customer_name": "Mei Chen", "status": "Resolved", "since": "2025-03-14"}
    assert set(rejected) == {"amount", "invented", "password"}  # no 42 in the text; unknown and sensitive names are refused


def test_numbers_and_explicit_dates_must_match_the_text():
    assert ground_args(skill(), {"amount": 1250.5}, "pay 1,250.50 dollars")[0] == {"amount": 1250.5}
    assert ground_args(skill(), {"since": "2025-03-03"}, "enquiries since March 3rd")[0] == {"since": "2025-03-03"}
    assert ground_args(skill(), {"since": "2025-03-09"}, "enquiries since March 3rd")[0] == {}
    assert ground_args(skill(), {"customer_name": "Priya Nair"}, "close the ticket for Mei Chen")[0] == {}


@pytest.mark.asyncio
async def test_route_returns_the_called_skill_and_a_cost_estimate():
    seen: dict = {}
    r = await router(reply(call("process-enquiry", customer_name="Mei Chen")), seen).route(
        "sort out the ticket from Mei Chen", [("process-enquiry", skill())], today=date(2025, 3, 15))
    assert (r.slug, r.args, r.request_id) == ("process-enquiry", {"customer_name": "Mei Chen"}, "req_9")
    assert r.cost_usd == pytest.approx((1000 * 0.125 + 100 * 0.5) / 1e6)  # the default model's documented prices
    assert seen["tools"][0]["name"] == "process-enquiry" and "2025-03-15" in seen["instructions"]
    assert "temperature" not in seen  # Anthropic models on the Moss key refuse it, so it is only sent when asked for
    assert "args" in r.to_dict() and "Mei Chen" not in json.dumps(r.to_dict())  # values are not copied into the plan log


@pytest.mark.asyncio
@pytest.mark.parametrize(("items", "reason"), [
    ([{"type": "message", "content": [{"type": "output_text", "text": "NONE"}]}], "model_called_no_tool"),
    ([call("process-enquiry"), call("process-enquiry")], "model_called_several_tools"),
    ([call("drop-database")], "model_called_unknown_tool"),
])
async def test_route_chooses_nothing_rather_than_guess(items, reason):
    r = await router(reply(*items)).route("do something", [("process-enquiry", skill())])
    assert r.slug is None and r.reason == reason


@pytest.mark.asyncio
async def test_unusable_replies_raise_so_the_caller_falls_back():
    skills = [("process-enquiry", skill())]
    for bad in (router({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": []}),
                router(reply({"type": "function_call", "name": "process-enquiry", "arguments": "{broken"})),
                router({"error": {"message": "nope", "code": "usage_limit_exceeded"}}, status=429)):
        with pytest.raises(ProviderUnavailable):
            await bad.route("x", skills)


@pytest.mark.asyncio
async def test_router_needs_at_least_one_and_at_most_max_tools():
    skills = [("process-enquiry", skill())]
    r_empty = MossSkillRouter(MossHttp("pid", "moss_k", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply())), max_retries=0))
    with pytest.raises(ProviderUnavailable):
        await r_empty.route("x", [])  # no skills: never call the model with an empty catalogue
    many = [(f"skill-{i}", skill()) for i in range(MAX_TOOLS + 2)]
    r_many = MossSkillRouter(MossHttp("pid", "moss_k", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply())), max_retries=0))
    with pytest.raises(ProviderUnavailable):
        await r_many.route("x", many)  # > MAX_TOOLS skills: cap the context, fall back to local matching
    ok = MossSkillRouter(MossHttp("pid", "moss_k", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply(call("process-enquiry", customer_name="Mei Chen")))), max_retries=0))
    r = await ok.route("x", skills)
    assert r.slug == "process-enquiry"


@pytest.mark.asyncio
async def test_the_request_body_sent_to_moss_is_redacted_before_the_key_sees_it():
    seen: dict = {}
    await router(reply(call("process-enquiry", customer_name="Mei Chen")), seen).route(
        "the password is sk-abcdefghijklmnopqrstuvwx and the card is 4111111111111111",
        [("process-enquiry", skill())], today=date(2025, 3, 15))
    assert seen["input"].count("[REDACTED]") >= 2
    assert "sk-abcdefghijklmnopqrstuvwx" not in seen["input"]
    assert "4111111111111111" not in seen["input"]


def test_cost_estimate_is_unknown_for_unpriced_models():
    assert estimate_cost("vendor/new-model", {"input_tokens": 10, "output_tokens": 10}) is None
    assert estimate_cost("anthropic/claude-sonnet-5.5", {"input_tokens": 1_000_000, "output_tokens": 0}) == 2.5  # cache-write rate: errs high


@pytest.mark.asyncio
async def test_temperature_is_sent_only_when_set():
    seen: dict = {}
    r = router(reply(), seen)
    r.temperature = 0.0
    await r.route("do something", [("process-enquiry", skill())])
    assert seen["temperature"] == 0.0


@pytest.mark.parametrize(("args", "request_text"), [
    ({"customer_name": "Ann"}, "assign it to Joanna"),
    ({"customer_name": "T-4"}, "reopen ticket T-45"),
    ({"since": "2031-07-04"}, "Book the room for this client"),
    ({"since": "2025-01-01"}, "export claims, 1 file"),
    ({"since": "2025-03-09"}, "enquiries since the last ticket"),
    ({"since": "2025-04-03"}, "enquiries since March 3rd"),
    ({"amount": 12}, "rows 1,2 please"),
    ({"amount": -3}, "since 2025-03-02"),
    ({"amount": 45}, "request days off for ticket T-45"),
])
def test_values_the_request_does_not_state_are_dropped(args, request_text):
    assert ground_args(skill(), args, request_text, date(2025, 3, 15))[0] == {}


@pytest.mark.parametrize(("args", "request_text"), [
    ({"customer_name": "Omar"}, "approve Omar's claim"),
    ({"customer_name": "T-45"}, "reopen T-45."),
    ({"since": "2025-03-14"}, "since yesterday"),
    ({"since": "2025-03-12"}, "since 3 days ago"),
    ({"since": "2025-03-10"}, "since last Monday"),
    ({"since": "2025-03-03"}, "since 3 March 2025"),
    ({"since": "2025-03-05"}, "since the 5th"),
    ({"amount": 5}, "give it 3-5 retries"),
    ({"amount": 40}, "pay $40 now"),
])
def test_values_the_request_states_are_kept(args, request_text):
    assert ground_args(skill(), args, request_text, date(2025, 3, 15))[0] == args


def test_local_parser_does_not_read_an_identifier_as_a_number():
    days = mk("leave", "Request leave", "Request days off", inputs=[InputSpec(name="days", type="integer")])
    assert resolve(days, "Request three days off for ticket T-45").missing == ["days"]
    assert resolve(days, "Request 3 days off for ticket T-45").values == {"days": 3}


def test_text_the_user_wrote_as_name_equals_value_beats_the_router():
    res = resolve(skill(), "close it, customer_name=Mei Chen", suggested={"customer_name": "close", "status": "Resolved"})
    assert res.values == {"customer_name": "Mei Chen", "status": "Resolved"} and res.sources["status"] == "moss_router"


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    httpx.Response(200, text="<html>gateway</html>"),
    httpx.Response(200, json=["not", "an", "object"]),
    httpx.Response(200, json={"status": "completed", "output": 7}),
    httpx.Response(200, json=reply({"type": "function_call", "name": "process-enquiry", "arguments": {"amount": 3}})),
])
async def test_badly_shaped_replies_fall_back_instead_of_crashing(response):
    r = MossSkillRouter(MossHttp("pid", "moss_k", transport=httpx.MockTransport(lambda _: response), max_retries=0))
    with pytest.raises(ProviderUnavailable):
        await r.route("x", [("process-enquiry", skill())])


@pytest.mark.asyncio
async def test_a_routing_timeout_is_sent_once_without_an_idempotency_key():
    seen: list[httpx.Request] = []

    def h(req: httpx.Request):
        seen.append(req)
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(ProviderUnavailable):
        await MossSkillRouter(MossHttp("pid", "moss_k", transport=httpx.MockTransport(h))).route("do something", [("process-enquiry", skill())])
    assert len(seen) == 1 and "idempotency-key" not in seen[0].headers
