# Tasks API test: goals with ground truth, then limit, cancel and error probes

Written 2026-11-26, before the first run of `scripts/moss_tasks_eval.py`. Changes after the first run go in a dated amendment.

## Why a second Tasks test

The earlier live runs went through AppPilot's adapter, which puts its own instructions in front of every goal (among them
"work only on the site the task starts from"). Those runs could not separate Moss behaviour from my instructions, and one
conclusion drawn from them had to be withdrawn (see `RUN_FACTS.md`). This test sends requests straight to `/v1/tasks`.

## Goals

Seven read-only goals on public practice sites (books.toscrape.com, quotes.toscrape.com, one dynamic-loading page on
the-internet.herokuapp.com), each with an `output_schema`: a category maximum, a category count, one product field, a
two-page lookup, a count across ten pages, a book that does not exist (right answer: `found=false`, no price), and a button
click followed by a wait. Ground truth is read from the same pages with plain HTTP before any task is created.
For the loading page the final text is produced by page script; its expected value is the page's published text, "Hello World!".

Each goal runs once on `moss-fast` and once on `moss-balanced`, four at a time, `max_cost_usd` 0.30, `max_runtime_seconds` 300.

Measures: status; whether `result.output` equals ground truth (strings ignore case, spacing and a leading "in "; numbers
exact); `verification.passed`; completed-but-wrong; reported cost, model calls, steps, browser seconds, timestamps.
One run per cell: this shows what happened, not a success rate.

## Probes

- Six invalid requests, which the reference says are refused: unknown field, runtime below 60 s, unknown model, schema that
  is not an object, environment type other than browser, effort outside low/medium/high.
- `max_cost_usd` 0.01: final status and error code, and billed cost against the cap.
- The same `Idempotency-Key` with the same body and with a different body; the files endpoint before the task ends.
- Cancel three running tasks about 6, 12 and 18 s into the run, polling every 2 s: the cancel reply, time to `cancelled`,
  and `usage` at the end and 20 s later.
- A goal that requires following a link to another domain (example.com "Learn more"), with no added instructions.

Spend stops being added once reported task cost reaches 2.50 USD per invocation. Not tested: attacks on the service,
private or metadata addresses, load.

## Amendment 1 (2026-11-26, after the goals and first probes)

In the first probes, one of three cancelled tasks answered the cancel with `cancel_requested: true`, then ran on and ended
`completed`; on all three finished tasks `cancel_requested` read `false`. To see whether this repeats, six more tasks of the
same goal are cancelled 10, 14, 18, 20, 22 and 24 s after first being seen running (`moss_tasks_eval.py cancel`). Reported:
final status, seconds from cancel to end, `cancel_requested` on the finished task, and whether an answer was returned.
