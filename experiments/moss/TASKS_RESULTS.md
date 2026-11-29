# Tasks API results (2026-11-26)

Protocol: [TASKS_PROTOCOL.md](TASKS_PROTOCOL.md). Script: `scripts/moss_tasks_eval.py` (requests go straight to `/v1/tasks`,
with nothing added to the goal). Logs: `logs/tasks-*.jsonl`, with request ids. 25 tasks ran; Moss reported $1.110 of model
cost and $1.118 in total (`usage.cost.total_usd`). `python scripts/moss_tasks_analyze.py` recomputes the cancel, usage and
cost figures from the logs, offline. It now also reads the 27 Nov log, so it prints 39 tasks ($1.607 / $1.620); the figures
here, except the last section, are 26 Nov only.

## Goals with ground truth: 14 of 14 correct

| Goal (read-only, public practice sites) | `moss-fast` | `moss-balanced` |
|---|---|---|
| Most expensive book in a category (title and price) | correct | correct |
| Number of books in a category | correct | correct |
| UPC of one book | correct | correct |
| First "humor" quote's author, then birth date and place from a second page | correct | correct |
| Count one author's quotes across 10 pages | correct | correct |
| Price of a book that does not exist (expected `found=false`) | correct | correct |
| Click Start, wait, report the text | correct | correct |
| **Model cost for the 7** | **$0.047** | **$0.460** |
| Cost per task | $0.0052–0.0081 | $0.057–0.083 |
| Create to finish, median (range) | 22 s (19–35) | 25 s (20–41) |

All 14 ended `completed` with `verification.passed: true`. Tasks started with no visible queue wait. One run per cell on
sites built for scraping practice: this is what happened, **not a success rate**, and it does not show where either tier
stops being enough. On this set `moss-balanced` cost about 10x as much for the same answers.

## Behaviour that matched the reference

- Six invalid requests were each refused with HTTP 400 before anything ran: unknown field, runtime of 30 s, unknown model,
  array `output_schema`, non-browser environment, `effort: "max"`. The messages were specific: the schema error shows how to
  wrap a list in an object, and the model error lists the accepted models.
- Same `Idempotency-Key` and body: the same task id with `Idempotent-Replayed: true`. Same key, different body: HTTP 422
  `idempotency_key_reused`.
- Files before the end: HTTP 409 `task_not_finished`. After a task ended: screenshots listed.
- `max_cost_usd: 0.01` on `moss-balanced`: `failed` / `budget_exceeded`, **billed $0.0237** (2 model calls). The guide says
  calls already running when the cap is reached still finish and bill, so this is documented; in practice the smallest
  allowed cap was overrun 2.4x.
- Without added instructions, "click Learn more" on example.com was followed to iana.org and reported correctly. (This is
  the case an earlier run of mine got wrong because of my own preamble; see `RUN_FACTS.md`.) I saw no request field that
  would limit a task to chosen domains.

## Behaviour that did not match

### 1. A cancelled task can still end `completed`

One goal (count quotes across 10 pages, `moss-balanced`) was cancelled mid-run 9 times. Every cancel returned HTTP 200 with
`cancel_requested: true`. The guide says a running task "ends `cancelled` soon after".

| Run | Final status | Ended after the cancel reply | Browser steps in the trace after the reply (s after it) |
|---|---|---|---|
| cancel_1 | cancelled | 11.2 s | 4.1, 9.0 |
| cancel_2 | cancelled | 3.7 s | 0.7 |
| cancel_3 | **completed**, answer returned | 12.4 s | 0.1, 5.9 (answer at 11.5) |
| 10 s | cancelled | 6.4 s | 3.6 |
| 14 s | cancelled | 2.5 s | 0.8 |
| 18 s | **completed**, answer returned | 12.2 s | 0.1, 6.2 (answer at 11.3) |
| 20 s | cancelled | 13.3 s | 0.4, 6.3 |
| 22 s | **completed**, answer returned | 6.1 s | 2.7 (answer at 5.2) |
| 24 s | **completed**, answer returned | 3.9 s | none (answer at 3.1) |

The first three names are from the first probe run; the rest are named after the planned delay from first seeing `running` to the
cancel (the actual delays were about 11.7-24.3 s).
Measured from each task's `started_at`, the 4 cancels sent within 17 s (7.5-16.2 s) all ended `cancelled`; of the 5 sent at 21 s or
later (21.1-25.7 s), 4 ended `completed`. All 5 late replies already showed 4 model calls; the 4 early ones showed 0. In 4 of 9 (`cancel_1`, `cancel_3`, 18 s, 20 s) the trace records two browser steps after the cancel reply, which suggests
at least one of the two began after it; some of these ended `cancelled`. Step times come from Moss's trace, reply times from my machine; the
two clocks differed by at most 0.19 s (bounded from task `created_at` against request send and receive times). A step's time
is when the trace recorded it, so a step shortly after the reply may have started before it.

### 2. `cancel_requested` reads `false` once the task has finished

All 9 finished tasks, cancelled and completed alike, read `cancel_requested: false`, although the reference describes it as
"Whether a cancel was requested". For the 4 that completed, the task object no longer shows that a cancel was ever sent. A
client that did not store that itself would treat the answer as a normal result.

### 3. `usage` lags the run, and sometimes does not move until the end

The guide says `usage` "updates as it goes" (reference: "Updated during the run").

- In **all 9 runs with a saved trace**, status reads still showed no model calls (0, or no value on a first read) after the
  trace had already logged 1-2 browser steps (one of these leads by only 0.17 s, inside the clock uncertainty). In the longer runs it later jumped from 0 to 4 calls.
- Across all 25 tasks, in 9 **every** read while `running` showed 0 or no value, and the totals appeared with the final status
  (the first cancel run: 9 polls over about 17 s, then 5 calls and $0.047). Some of these 9 are short (the budget probe had 2
  reads), where a late first update would be unremarkable on its own.

In the 27 Nov repeat, usage moved during all 14 runs, after 4–5 status reads showing nothing or zero. Polling lagged, so a
client should not rely on it alone to watch spend or to decide when to cancel.

### Gaps in the reference

- `GET /v1/tasks/{id}/trace` works (steps, URLs and timestamps; it is what made finding 1 checkable). The SDK changelog
  mentions `trace`, but the REST route table and the Tasks guide do not.
- The task object had fields I did not find on either Tasks page: `title`, `trace_available`, `video_available`,
  `video_state`, `live_url`, `webhook`, `zero_data_retention`, `content_expires_at`, `content_deleted_at`.
- The unknown-model error offers `moss-balanced-handoff` and `moss-fast-beta`; I did not find either in the docs I read.

## What AppPilot changed because of this

`providers/moss_tasks.py` now sends `output_schema`, reports a schema mismatch as failed, and does not report a task as
succeeded after sending a cancel that Moss did not refuse (`completed_after_cancel`). It records the cancel before sending it,
in memory only, so this is lost on restart. Covered by mock
tests in `tests/test_moss_http_tasks_inference.py`; the changed adapter was not re-run live.

## Not tested

More than 6 tasks at once (goals ran four at a time, the six later cancels together) or the 20-queued limit, `time_limit`, `no_answer`, logins, form submission or any write, bring-your-own
key, file download contents, expiry after 7 days, and anything hostile (private or metadata addresses, load).

## 2026-11-27: second run of the ground-truth goals

Same script (`scripts/moss_tasks_eval.py goals --yes-spend-credits`), the same 7 read-only goals on public practice sites,
the same two tiers (`moss-fast`, `moss-balanced`), each request sent with `output_schema`. The script calls the REST API
directly, not through AppPilot's adapter. Raw log: `logs/tasks-goals-20261127T073554Z.jsonl`.

| Tier | Correct | Model cost, 7 tasks | Cost per task | Create to finish, median (range) |
|---|---|---|---|---|
| `moss-fast` | 7/7 | $0.0536 | $0.0055 to $0.0123 | 28 s (21 to 59 s) |
| `moss-balanced` | 7/7 | $0.4435 | $0.056 to $0.073 | 23 s (21 to 30 s) |

All 14 ended `completed` with `verification.passed: true`; total reported spend $0.497. The first run the day before had
medians of 22 s and 25 s, so the order of the tiers on speed flipped between runs.

**Not repeated on this day:** the invalid-request, idempotency, files-before-end, budget, cancel and off-site-link probes.
Their results above come from 2026-11-26 only.
