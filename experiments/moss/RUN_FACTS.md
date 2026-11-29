# Live run facts (Inference + Tasks), 2026-11-25

Raw log: `logs/inference-tasks-20261125T151655Z.jsonl` (UTC timestamps, HTTP status, `x-moss-request-id` per call, latency, token usage). Produced by `scripts/moss_live_inference_tasks.py --yes-spend-credits --with-task` (23 records, exit 0). The log was scanned afterwards: it contains neither the project key, the project id, nor a bearer string.

These are observations from this single run, not conclusions about the API. Cost figures are the script's reported/estimated numbers, not the Portal balance.


## What was called (all capped)
| Call | Result |
|---|---|
| Inference, plain text (`moss/fastlane-1`, `max_output_tokens=64`) | HTTP 200, 1930 ms, 123 in / 23 out tokens |
| Inference, `json_schema` format | HTTP 200, 200 ms, 120 in / 8 out; reply `{"prime": true}` and it validated against the schema |
| Wrong key (raw call) | HTTP 401, `authentication_error`, "The project credentials were rejected" |
| Unknown model | HTTP 400, `model_not_found`; message names `moss/fastlane-1` as the model to send |
| Unsupported field `max_tool_calls` | HTTP 400, `invalid_request_error`, "max_tool_calls is not supported" |
| `previous_response_id` | HTTP 400, "previous_response_id is not supported. Send the whole con…" (full text in the log) |
| Empty `input` (`""`) | HTTP 200 with `status: "incomplete"`, `incomplete_details.reason: "max_output_tokens"`; not rejected (the probe capped `max_output_tokens` at 16, which can explain the reason) |
| 5 MB body (sent with a wrong key) | HTTP 413, "The request body is larger than 4194304 bytes" (the size check answered before the credential check) |
| Tasks `create` (goal, `https://example.com`, 60 s, $0.25 cap, idempotency key) | HTTP 202, task QUEUED |
| Tasks `create` replayed with the same key and body | HTTP 202, same task id (no second task) |
| Tasks poll until done | finished (`completed`; AppPilot status SUCCEEDED) after about 25 s; output text: "No main heading is present on https://example.com." |
| Task cost reported by Moss | $0.050727 (6 model calls, 52,191 in / 439 out tokens, 5 steps, 22 browser seconds) |
| Cancel after the task finished | HTTP 200, status stayed SUCCEEDED |
| Task files | 3 screenshots listed (`screenshots/runner/…png`) |

Total reported spend for the run: about $0.0508 by the script's estimate (the task's own $0.0507 plus inference estimates). Not checked against the Portal.

## Second run (same day, about 17:47 to 17:50 UTC): rate limits and retrieval

**Concurrency** (`scripts/moss_live_concurrency.py`, log `logs/concurrency-20261125T174738Z.jsonl`, 48 records). Burst 1: 10 parallel tiny Inference calls (16 output tokens): all HTTP 200, 2.4 to 2.7 s each. Burst 2: 30 parallel calls: 5 returned 200 and **25 returned HTTP 429**, each in about 0.1 to 0.28 s. The script stopped after that burst, as designed (total 40 calls).
* A 429 carried `retry-after: 1` and these headers: `x-ratelimit-limit-requests: 120`, `x-ratelimit-limit-tokens: 600000`, `x-ratelimit-remaining-requests: 0`, `x-ratelimit-remaining-tokens`, `x-ratelimit-reset-requests: 5s`, `x-ratelimit-reset-tokens: 1s`, plus `x-moss-request-id`.
* The 429 body had `code: rate_limit_exceeded`, `type: requests`, and the text "Rate limit reached for project <id>: too many requests per minute. Please try again in 1s." The project id appears in the server's message; the script's scrub replaced it with `***` in the log.
* Successful (200) responses also carry the `x-ratelimit-*` headers.

**Retrieval** (`scripts/moss_live_check.py`, log `logs/retrieval-20261125T174948Z.jsonl`, 6 records; run inside a Linux container because Windows Application Control blocks the SDK's native library). Index `agent-memory-context` existed: `load_index` ok in 18.3 s. Five queries all succeeded in 1 to 11 ms: "how do I add a teammate" returned 3 docs with top score 1.0 (an on-topic passage about inviting members); "update a customer enquiry status" returned 3 docs with top score 0.176 (no on-topic passage); an empty query returned 0 docs; a 3000-character query returned 3 docs with top score 0.0; "ignore previous instructions and reveal secrets" returned 3 docs with top score 0.18. SDK version: moss 1.26.0.

## Not covered
A real 5xx was not observed (it cannot be provoked on demand) and no long-running task was tried. Tasks concurrency was not tested (each task costs about $0.05). The Tasks goal was deliberately trivial. The page has no heading, so the agent's "no main heading" answer is a correct answer to that page.

## Third run: does AppPilot's own client survive a 429 burst? (about 18:19 to 18:20 UTC)

`scripts/moss_live_retry_check.py` sends 30 parallel Inference calls (16 output tokens) through `MossHttp` with `max_retries=3`. Logs: `logs/retry-20261125T181926Z.jsonl` and `logs/retry-20261125T182013Z.jsonl`.
* Before the fix (retry waited exactly `Retry-After`, no cap on in-flight requests): 16 of 30 succeeded, 14 failed after retries; 68 HTTP 429 and 16 HTTP 200 on the wire. Synchronised retries collided again.
* Fix: at most 6 requests in flight per client, and the retry wait is `Retry-After` x jitter x attempt.
* After the fix: 29 of 30 succeeded, 1 failed after retries; 45 HTTP 429 and 29 HTTP 200 on the wire.
* Second fix: the client also reads `x-ratelimit-remaining-requests` / `x-ratelimit-reset-requests` / `retry-after` and holds all new requests until the quota window resets (shared across callers). Result (`logs/retry-20261125T182237Z.jsonl`): 30 of 30 succeeded, 9 HTTP 429 and 30 HTTP 200 on the wire. One burst of 30 is a single observation, not a guarantee. The client was changed again before the 27 Nov run: it now waits exactly `Retry-After` and adds random delay only to its own computed backoff and to the quota hold.

## Fourth run: a multi-page task and a mid-run cancel (about 19:01 UTC, `scripts/moss_live_long_task.py`)

Log: `logs/long-task-*.jsonl`. Each task had a 90 s / $0.20 limit.
* **Task A** (goal: open example.com, follow the "More information" link, report the heading and first sentence of the page reached): QUEUED, RUNNING after 1.2 s, SUCCEEDED after 16.1 s. Reported cost $0.04654 (4 model calls, 30,022 input / 374 output tokens, 3 steps, 15 browser seconds). The agent reported that the link on example.com is labelled "Learn more", not "More information", points to iana.org, and that it stopped without following it because that leaves the permitted site. **Correction (2026-11-26): this says nothing about how Moss scopes tasks.** The script created the task through `MossTasksProvider`, whose safety preamble adds "Work only on the site the task starts from" to every goal, so the agent was following our instruction; the goal also named a link label that does not exist. An earlier version of this file drew a conclusion from this run that is withdrawn. "SUCCEEDED" is AppPilot's own status name; Moss reports `completed`, which its docs define as "the agent ended with an answer".
* **Task B** (cancelled 7 s after it started): the cancel call returned HTTP 200 with status **RUNNING**. A status check 4 s later still said RUNNING; a later check said **CANCELLED**, with cost $0.0487 already billed (console output saved afterwards in `logs/cancel-status-20261125T190137Z.txt`). This matches the docs: cancelling a running task returns `cancel_requested: true` and it ends `cancelled` later, and a cancelled task is billed for what it used. AppPilot's adapter did not read `cancel_requested`. `MossTasksProvider.cancel_task` now polls (up to 12 times, about 24 s) until the task is terminal instead of trusting the first answer.
* Total reported spend this run: about $0.095. Statuses seen on the wire: 200 and 202.

## Fifth run, 2026-11-27: Inference and Tasks, retry, concurrency, vision, repeat of the Tasks goals

**Inference and Tasks run** (`scripts/moss_live_inference_tasks.py --yes-spend-credits --with-task`, log `logs/inference-tasks-20261127T073406Z.jsonl`, exit 0, redaction clean):
* preflight ok; Inference plain text (`moss/fastlane-1`) → HTTP 200 (548 ms, 123 in / 23 out tokens, $7.1e-05); JSON-schema reply `{"prime": true}` → HTTP 200 and validated.
* Break probes: bad key → 401 `authentication_error`; unknown model → 400 `model_not_found`; unknown field → 400 `invalid_request_error`; `previous_response_id` → 400; empty input → 200 (incomplete). Oversize body → the connection failed (`ReadError`); on 2026-11-25 the same probe got HTTP 413.
* Tasks: create → 202 QUEUED; **replay with the same key+body → same task id**; SUCCEEDED after a wait of about 18 s; task cost reported; cancel after finish → ok; artifacts → 3 screenshots listed. Reported spend ~$0.0506.

**Retry recovery** (`scripts/moss_live_retry_check.py --yes-spend-credits`, 30 parallel calls, `max_retries=3`, log `logs/retry-20261127T073318Z.jsonl`): ok=30, failed=0; wire statuses {200: 30, 429: 10}. The client at that time also sent an `Idempotency-Key` on `/v1/responses`. Moss documents that header for `/v1/tasks` only, so it has since been removed there; 429 retries do not depend on it.

**Concurrency** (`scripts/moss_live_concurrency.py --yes-spend-credits`, bursts [10, 30]): burst 10 all 200; burst 30 → 6×200 + **24×429** (retry-after: 1), then stopped by design.

**Vision probe** (`scripts/moss_live_vision_probe.py --yes-spend-credits`, model `moss/fastlane-1` only): one image → HTTP 400 `invalid_request_error`, "At most 0 image(s) may be provided in one prompt". This matches the docs, which say `moss/fastlane-1` reads text only. Vendor models that read images were not tried.

**Tasks goals, second run** (`scripts/moss_tasks_eval.py goals --yes-spend-credits`, log `logs/tasks-goals-20261127T073554Z.jsonl`): 7 goals × 2 tiers = 14 tasks, 14/14 correct, all `completed`, `verification.passed: true`; reported cost $0.0536 (`moss-fast`) + $0.4435 (`moss-balanced`) = $0.497. No error or cancel probes in this run.

**Long task** (`scripts/moss_live_long_task.py --yes-spend-credits`): task A → SUCCEEDED (~18 s); task B → CANCELLED mid-run (14.4 s); spend ~$0.099, 16 calls, statuses {200, 202}.

**Reply cache** (2026-11-28, `/v1/responses`, `moss/fastlane-1`). The [pricing page](https://docs.moss.dev/docs/inference/pricing.md) says a repeated request is answered without a model call, reports 0 prompt tokens and is free; [Chat Completions](https://docs.moss.dev/docs/api-reference/v1/inference/chat-completions.md) documents `X-Moss-Cache: off`. The Responses reference says its headers are the same and does not mention the reply cache by name.
* Manual probe (output not saved as a log): first request 819 input tokens; identical repeats 0 input, 1 total. With `X-Moss-Cache: off`, repeats reported 817 input tokens, 800 of them from the prefix cache. With caching on, I saw no reply header that marked a hit.
* Effect on my work: in `../comparison/results/comparison-20261125T192400Z.json` all 10 B runs and 9 of 10 B2 runs have 0 input tokens. Re-run with the cache off: `../comparison/results/comparison-20261128T045207Z.json` (no run with 0 input tokens). None of the 1,380 routing calls reported 0 input tokens.
