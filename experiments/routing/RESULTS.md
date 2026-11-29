# Skill routing results (2026-11-26)

Question, material and measures: [PROTOCOL.md](PROTOCOL.md). 20 skills, 60 requests (40 that one skill answers, 12 near misses,
8 unrelated). **I wrote the skills, the requests and the expected answers, so read these as a comparison on one small synthetic
set, not as accuracy on real traffic.** Costs are script estimates from the documented prices, not the bill.

## Local matcher against Moss Inference

| | Right skill (of 40) | Wrong skill | False accepts (of 20) | Inputs exact |
|---|---|---|---|---|
| Local matcher (no model) | 16 | 3 | 12 | 17/25 |
| `moss/fastlane-1`, 3 runs, service default temperature | 38, 40, 40 | 0 | 4, 4, 3 | 69/69, 72/72, 72/72 |
| `moss/fastlane-1`, 3 runs, temperature 0 | 39, 39, 39 | 0 | 4, 4, 4 | 71/71 each |

"Inputs exact" counts expected values on correctly routed requests. The router adds a local check that drops text and number
arguments it cannot find in the request, using simple matching rules (dates by rules of thumb). At the time of these runs,
fixed-option and true/false values were not checked against the text.

**The check was tightened after these runs** (the first version accepted, for example, `Ann` from "Joanna" and almost any date
next to the word "this"). `rescore.py` replays every logged argument through the current check, offline: no score changes. One of
the 1,380 router rows differs (re-checked 2026-11-28): on "Approve Omar's pending expense claim", which no skill answers, a made-up
`status=Resolved` is no longer used, because the request names a different option. Three local-matcher rows lose a wrong value (`-117` read from `INV-117`, and the
year of a date read as an amount or a day count); with today's parser its "inputs exact" would be 18/25. The table shows the runs as recorded.

## Twelve models through the same function tools

1,380 router calls were made; none failed, and each logged row has a request id and token counts. All 12 models made function
calls. A bug in the logging script left the per-call HTTP status list empty on 620 rows (all 760 recorded lists are a single
200), so for those rows the log cannot show whether a call was retried first. p50 is per call, from my machine.

| Model | Runs | Right skill (of 40) | False accepts (of 20) | p50 ms | Est. USD per 60 requests |
|---|---|---|---|---|---|
| `moss/fastlane-1` | 6 | 38–40 | 3–4 | 358–380 | 0.017–0.018 |
| `anthropic/claude-haiku-5.5` | 3 | 39–40 | 0 | 884–894 | 0.0045–0.0049 |
| `deepseek/deepseek-v4.1-flash` | 3 | 39–40 | 0 | 1066–1122 | 0.0047–0.0064 |
| `qwen/qwen3.8-flash` | 3 | 40 | 0 | 1772–1962 | 0.0094–0.0098 |
| `google/gemini-3.5-flash-lite` | 1 | 39 | 0 | 761 | 0.035 |
| `moonshotai/kimi-k3` | 1 | 40 | 0 | 1208 | 0.119 |
| `anthropic/claude-sonnet-5.5` | 1 | 40 | 0 | 1544 | 0.077 |
| `openai/gpt-6.1-terra` | 1 | 39 | 0 | 1496 | 0.014 |
| `z-ai/glm-5.3-flash` | 1 | 38 | 0 | 1627 | 0.018 |
| `google/gemini-3.8-flash` | 1 | 40 | 0 | 3316 | 0.124 |
| `openai/gpt-6-luna` | 1 | 39 | 1 | 1276 | 0.0022 |
| `minimax/minimax-m3.1-flash` | 1 | 40 | 1 | 921 | 0.0058 |

What stands out:

- **fastlane is the fastest by about 2x and is the one that most often acts when it should refuse.** All its false accepts were
  near misses; all 8 unrelated requests were refused in every run. In the temperature-0 runs it chose `mark-invoice-paid` for
  "Void invoice INV-104", `create-ticket` for "Reopen ticket T-45" and for "Change the priority of ticket T-88 to Urgent",
  and `expense-status` for "Approve Omar's pending expense claim". Three of those four are skills that write. Temperature 0
  made the runs repeatable; it did not reduce the false accepts.
- **One request was hard for several models:** "Pull up the email address on the ticket from Lucas Meyer" was missed (no tool
  call) in at least one run by fastlane, DeepSeek flash, GLM flash, Gemini flash-lite and GPT terra.
- GLM flash once called several tools for a request with several steps; the router treats that as no choice.
- `fastlane-1` also returned 8 calls naming no offered tool, across its six runs, all on requests no tool fits (the name
  was not logged). The router treats them as no choice, so they are not counted as false accepts.
- Kimi K3 picked the right skill every time but left out 6 of 72 stated values (names, an id, a room). None of its values
  were wrong.
- **Cost ranking depends on caching.** Every request carries the same 20 tool definitions. Working back from the estimates,
  cached input was about 96% for Haiku, 95–97% for the OpenAI models and Sonnet, 68–70% for fastlane (six runs) and 0% for
  the two Gemini models (the script treats a missing cached-token field as 0, and raw usage was not logged, so that 0% may only
  mean the field was absent). A workload without a repeated prefix would rank differently.

**Product default:** `anthropic/claude-haiku-5.5` (`MOSS_ROUTING_MODEL`). A false accept can run the wrong write action, so I
weighted it above latency. I chose the model after seeing results on this set, so its 0/20 is optimistic; it needs a fresh
set of requests to confirm. `moss/fastlane-1` is the option when latency matters more and every write is confirmed.

## Retrieval index arm

One `moss-minilm` index with a document per skill, queried through the Python SDK 1.26.0 under WSL Ubuntu (on my Windows
machine, Application Control blocked the SDK's native library).

| Query mode | Right skill first (of 40) | In top 3 | False accepts at the best threshold* |
|---|---|---|---|
| Default (hybrid) | 27 (28 by highest score) | 34 | 12/20 (27 right) |
| Semantic only (`alpha=1`) | 29 | 33 | 12/20 (29 right) |
| Keyword only (`alpha=0`) | 18 | 29 | 14/20 (18 right) |

\* The threshold was picked on this same set, which flatters it. Without a threshold every request gets a hit.

No score cut separated requests a skill answers from requests none does. This agrees with the docs, which say scores are not
calibrated. For this job retrieval can shortlist skills but cannot say "none of these"; the function-tool router can.
AppPilot therefore does not use the index to choose a skill.

## Logs

`logs/routing-*.jsonl` (one row per call, with request ids and HTTP statuses) and `logs/index-*.jsonl`. Each starts with the
SHA-256 of the dataset. The router file's hash differs between the first and later sweeps: the optional `temperature` setting was
added for Amendment 1. The committed file matches neither, because the default model and the argument check changed afterwards
(see above). The dataset and system prompt hashes are in each log header.

Reproduce (spends credits), from `backend/`:

```
.venv/Scripts/python.exe ../experiments/routing/run_routing.py --lexical
.venv/Scripts/python.exe ../experiments/routing/run_routing.py --models moss/fastlane-1 --runs 3 --yes-spend-credits
```
