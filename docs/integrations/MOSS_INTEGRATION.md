# Moss integration

**Status: Moss Inference chooses skills and reads their inputs (opt-in). Tested with mock transports; live runs from 2026-11-25 to 2026-11-28.** Evidence: [routing results](../../experiments/routing/RESULTS.md), [Tasks results](../../experiments/moss/TASKS_RESULTS.md), [live runs](../../experiments/moss/RUN_FACTS.md).

## What is wired into the app, and what leaves your machine

Every row is off by default and needs the project id, the key and its own flag.

| Feature (flag) | Where the app calls it | What is sent to Moss |
|---|---|---|
| Skill routing (`MOSS_ROUTING_ENABLED`) | Planning of every new task | Request text (secret-looking substrings redacted), skill names and descriptions (which include intent phrases), names, types, descriptions and options of non-sensitive inputs, today's date |
| Semantic check (`MOSS_INFERENCE_ENABLED`) | Verification, only for a skill that declares a `semantic` check. AppPilot's learning step and bundled demos create none, so it takes a hand-written or imported skill | The check's claim, the final page text and the task outputs, with secret-looking substrings redacted. Redaction is pattern-based: names and other personal data on the page are sent. A reply without a verbatim quote, or any error, is inconclusive |
| Retrieval memory (`MOSS_RETRIEVAL_ENABLED`) | Planning | Request text, redacted |
| Category suggestion (`run_inbox.py --moss-categories`) | Receipt inbox, merchants the rules do not know | Merchant name |
| Tasks (`MOSS_TASKS_ENABLED`) | **Not wired into the task flow.** The app builds the adapter and shows its status; only tests and the live scripts run tasks through it | Nothing from the app |

## Skill routing: where Moss sits in the request path
Set `MOSS_ROUTING_ENABLED=true` (with the project id and key). When a task is planned:

1. Each usable saved skill is offered to Moss Inference as one function tool (`apppilot/inference/moss_router.py`). The request text (secret-looking substrings redacted), skill names, descriptions and non-sensitive input definitions are sent. Inputs marked sensitive are never offered.
2. The model calls one tool or none. Several calls or an unknown tool name count as none.
3. Arguments are checked locally. Text must appear in the request as whole words or a whole identifier; numbers must stand on their own (not the digits of `T-45`); dates must match the day the request names (rules of thumb). Anything else is dropped. A fixed-option value must be an allowed value; if the request names one or more options and the model picked none of them, no value is used and the user is asked. True/false values from the model are never used. Values from the form, or typed as `name=value`, win over model values.
4. The choice then goes through the same status, application-scope, policy, approval and independent-verification steps as before. Moss proposes; it does not execute or verify.
5. If Moss fails (error, cut-off or unusable reply), planning falls back to the local matcher and the plan records why. If Moss answers "none", the task is not run, even when words overlap.

The default model is `anthropic/claude-haiku-5.5` through Moss. On a 60-request set that I wrote, the local matcher picked the right skill for 16 of 40 and accepted 12 of 20 requests no skill answers; Haiku gave 39 to 40 of 40 and 0 of 20 in 3 runs; `moss/fastlane-1` gave 38 to 40 and 3 to 4 of 20 in 6 runs, at less than half the latency. The model was chosen on that same set, so treat its result as optimistic. A false accept can still happen: keep approval on for writes you cannot undo.

## Spend records and the soft cap
Each routing reply and semantic-check reply that can be read, or that reports token usage although it cannot be used, is stored as a usage record with its model, token counts and a cost estimated from the documented prices (`kind` `routing` or `verification`; `apppilot/db/usage.py`). The analytics endpoint reports them as `estimated_model_cost_usd`, apart from `provider_reported_cost_usd`. `MOSS_BUDGET_USD` (unset by default) caps that total per workspace over its whole life: at the cap, planning uses the local matcher and the plan says `budget_exceeded`, and a semantic check comes back inconclusive, never passed. It is a soft cap, not a billing guarantee: see "Model spend" in [KNOWN_LIMITATIONS](../KNOWN_LIMITATIONS.md). Mock-tested; no live Moss call was made for this change.

## Retrieval memory (advisory)
Only what the Moss quick-start documents: `MossClient(project_id, project_key)`, `await client.load_index(name)`, `await client.query(name, text, QueryOptions(top_k=n))` returning `docs` with `.score` and `.text`. (This section describes the advisory memory adapter only.)
AppPilot uses this as an **optional, advisory retrieval source**: when configured, the top results for a task request are added to `plan.memory` as `community`-layer notes (lowest weight, injection-scanned, capped at 500 characters). They never choose actions, selectors or input values (ADR-014).

## Also implemented (not from the retrieval quick-start)
* **Moss Inference** (`apppilot/inference/moss.py`, `POST /v1/responses`, default model `moss/fastlane-1`): implements `InferenceProvider`, used by the verifier's semantic check and the inbox category helper. `reply_cache=False` sends `X-Moss-Cache: off`; the comparison experiment uses it, because the reply cache otherwise replays repeated runs. Sends only documented fields, validates JSON-schema replies locally, reports cost from the documented per-token prices. Off unless `MOSS_INFERENCE_ENABLED=true`.
* **Moss Tasks** (`apppilot/providers/moss_tasks.py`, `/v1/tasks`): an *execution-goal* provider. A Moss agent works toward a natural-language goal in a cloud browser. Guard rails enforced in code: goal tasks only (skill replay is never delegated), public http(s) start URL only (the cloud browser cannot reach localhost), a safety preamble in every goal, hard `limits` (runtime and USD) on every task, `Idempotency-Key` passthrough, Moss `completed` mapped to provider-reported SUCCEEDED only (AppPilot still verifies independently). Tasks has no per-step approval, so it must not be used for HIGH-risk work. Off unless `MOSS_TASKS_ENABLED=true`.
* Shared client `providers/moss_http.py`: Bearer `project_id:project_key`, retries as described below, key and project id scrubbed from errors.
* **Live runs:** 2026-11-25 (Inference, Tasks, retrieval, rate-limit bursts), 2026-11-26 (routing across 12 models, a skill index, 25 browser tasks) and 2026-11-27 (Inference and Tasks through the adapters, retry recovery from real 429s, a concurrency burst, one image probe, a repeat of the 14 Tasks goal runs), and 2026-11-28 (comparison re-run with the reply cache off, recordings). Every live script refuses to run without `--yes-spend-credits`. Through the Tasks adapter, 2026-11-27 covered create, replay with the same key, completion, artifacts, one mid-run cancel that ended `cancelled` and a cancel after completion. **Mock-tested only:** the adapter's `output_schema` handling and its handling of a task that completes despite a cancel.
* The product does not create or upload indexes. `experiments/routing/run_index.py` created one (`apppilot-skills`) through the SDK for the retrieval comparison.

## Configuration (`.env`, never committed)
| Variable | Meaning |
|---|---|
| `MOSS_PROJECT_ID` | Project id from the Moss portal |
| `MOSS_PROJECT_KEY` | Secret project key |
| `MOSS_RETRIEVAL_ENABLED` | Query the index for advisory notes (default `false`); sends the redacted request text |
| `MOSS_INDEX_NAME` | Index to query (default `agent-memory-context`) |
| `MOSS_TOP_K` | Results per request (default 3) |
| `MOSS_ROUTING_ENABLED` | Let Moss Inference choose the skill (default `false`) |
| `MOSS_ROUTING_MODEL` | Routing model (default `anthropic/claude-haiku-5.5`) |
| `MOSS_BUDGET_USD` | Soft cap on estimated routing and semantic-check spend per workspace (default: no cap) |
Install the SDK with `pip install moss` (lazy import: AppPilot runs without it). With either credential missing, or the feature's `MOSS_*_ENABLED` flag off, nothing is sent for that feature.

## Behaviour and errors
Index load happens once per process. Every failure (missing SDK, network, auth, timeout 8 s) returns no results and logs only the exception type; the key is never logged. A failing Moss can never block or fail a task.

### Retries, idempotency and upstream error mapping
Moss documents `Idempotency-Key` for `POST /v1/tasks` only, so only the Tasks adapter sends it (the caller's key, or a generated `apppilot-task-<uuid>`). A POST that timed out or got a 5xx may already have been billed, so without a key it is not re-sent unless the server answers `x-should-retry: true`. That covers every `/v1/responses` call.

Following the documented retry rules, connection failures and 408/409/429/5xx are candidates for a retry (default 2), waiting `Retry-After` when it is 60 s or less; `x-should-retry: false` and 424 `failed_after_tool_call` stop it. **AppPilot's own choice, not a documented rule:** `usage_limit_exceeded`, `too_many_queued_tasks` and `task_not_finished` are not retried.

The Inference and Tasks adapters map upstream errors as follows: HTTP 429 and the `rate_limit_exceeded` / `too_many_queued_tasks` / `quota_exceeded` codes → `rate_limited`; 401/403 → provider unavailable; 402 → budget exceeded; 404 → not found; other 4xx → validation failed; anything else → provider unavailable. The router treats any failure as "fall back to local matching".

## Testing
`backend/tests/test_moss_adapter.py` (fake client, no network). Routing: `tests/test_moss_router.py` and `tests/test_orchestrator.py`. Billable live checks live in `scripts/moss_*.py` and `experiments/routing/`; their logs are redacted of the project id and key.

## Where Moss is used in this repo, and how it helps (measured)
| Moss product | Used for | Evidence |
|---|---|---|
| Inference function tools | Skill selection and input reading (see "Skill routing" above) | [routing results](../../experiments/routing/RESULTS.md) |
| Inference (`moss/fastlane-1`) | (1) the model behind the generic-agent baseline in the comparison; (2) advisory category suggestion for unknown merchants in the receipt inbox (merchant name only, schema-constrained, falls back to rules) | Baseline: [comparison results](../../experiments/comparison/RESULTS.md), USD 0.08 for 334 calls. Category helper: 5/20 → 19/20 ([results](../../experiments/documents/RESULTS.md)). Retry/quota handling hardened after a live 429 burst ([run facts](../../experiments/moss/RUN_FACTS.md)). |
| Tasks | Adapter and direct evaluation of cloud-browser goal tasks on public pages (not wired into the app's task flow). `completed` means the agent ended with an answer, so answers were checked against known values. The adapter refuses localhost URLs because the browser runs in Moss's cloud (not probed against Moss) | [Tasks results](../../experiments/moss/TASKS_RESULTS.md), RUN_FACTS (runs 1, 4 and 5) |
| Retrieval | Advisory memory for planning, never an executor. A skill index was also measured and is not used for routing: no score cut separated "no skill fits" | RUN_FACTS (run 2), [routing results](../../experiments/routing/RESULTS.md) |

`moss/fastlane-1` is documented as text-only (an image probe returned HTTP 400), so receipt reading is local OCR. Image input on vendor models was not tested.
