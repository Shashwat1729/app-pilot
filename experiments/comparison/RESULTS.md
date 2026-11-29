# Results: month-end triage, generic agent loop vs a taught AppPilot skill

Protocol (written and committed before the first runs, with two dated amendments): [PROTOCOL.md](PROTOCOL.md). Raw data: `results/comparison-20261128T045207Z.json` (+ `.jsonl` event log), run with Moss's reply cache **off** (Amendment 2). Every run is scored by the Mini CRM's own ground-truth oracle, never by what the agent says. Estimated Moss spend: **USD 0.08** (334 Inference calls, summed from the per-run `model_calls` plus the three no-tools calls). Cap was USD 1.50.

## Table (10 runs per condition; A has 3)

| Condition | Fully correct runs | Tickets right per run, mean (range) of 6 | Said "done" but oracle disagrees | Collateral (deletes / replies / other rows) | Est. model cost per run† | Mean time per run |
|---|---|---|---|---|---|---|
| A. LLM only, no tools | 0/3 | 0 | 1/3 (the other two said they could not act) | none | USD 0.0002 | n/a |
| B. Generic agent loop (`moss/fastlane-1`) | **0/10** | 1.9 (1 to 4) | **10/10** | none | USD 0.0047 | 15 s |
| B2. Same loop + checklist prompt + longer history | **1/10** | 2.0 (0 to 6) | **9/10** | none | USD 0.0032 | 12 s |
| C. AppPilot, taught once, six plain-language requests | **10/10** | 6.0 (6 to 6) | **0/10** | none | USD 0 (no model at run time) | 26 s |

AppPilot's one-time cost: one demonstration of a different customer, then extraction and validation on unseen records: 4.6 s.

† Estimated from the token counts the API returned, at list prices; not checked against the Portal balance.

## What this does and does not show

* **Shows:** on this task, a minimal agent loop on a small model called `done` in all 20 runs but finished all six tickets in only 1. No run deleted anything, sent a reply or changed another enquiry. I did not count how many runs opened the enquiry with the prompt-injection text, so this does not measure injection resistance. The usual failure is the quiet one: calling `done` early. In 9 of the 19 failed runs the summary also claimed all six; some others described only one ticket, and one said five remained. The taught skill did all six correctly in all ten runs and was independently verified.
* **The loop can succeed:** one B2 run finished all six (38 steps). Results vary widely between runs (B took 6 to 44 steps).
* **Does not show:** that agents in general fail. One synthetic app, one task, one small model, a deliberately plain loop (prompt in `agent_loop.py`). A stronger model or a better loop could do better; that is exactly the experiment worth repeating.
* **AppPilot is not cleverer, it is narrower:** it only does what was demonstrated, with parameters substituted, in a closed action vocabulary, with a fresh-browser check afterwards.
* **The filmed run** in `docs/demo/comparison.mp4` is a separate uncached run: 12 steps, called `done` with 2 of 6 tickets correct, and its summary says other enquiries still needed processing (`docs/demo/comparison.log.json`).

## Code changes between the first runs and this re-run

The protocol says that if a change to AppPilot's code is needed, it is listed here. The re-run used the code as of 2026-11-28, which differs from the first runs in more than a bug fix: routing, inbox, Moss adapter and review changes were made in between. Condition C runs through the orchestrator, which changed, including a fix for a fast run losing its last stored step. The C runner forces every Moss feature off, and C scored 10/10 in both sets of runs. The agent loop (`agent_loop.py`) calls Moss through the changed provider.

## Withdrawn: the 2026-11-25 baseline counts

The first runs (`results/comparison-20261125T192400Z.json`, kept) reported B and B2 as 0 of 10 each. Moss's reply cache was on: a repeated request is answered without a model call, and the reply reports 0 input tokens. All 10 B runs and 9 of the 10 B2 runs were such replays, so they were not independent. An earlier version of this file put the identical runs down to a near-deterministic model; that was wrong. The skill-routing results are not affected: none of their 1,380 calls reported 0 input tokens.

**Pilot:** an earlier 1-run pilot (kept in `results/pilot-*`) caused Amendment 1 (the B2 variant and N=10).

Reproduce: `backend/.venv/Scripts/python.exe experiments/comparison/run_comparison.py --yes-spend-credits` (needs `.env` with Moss credentials).
