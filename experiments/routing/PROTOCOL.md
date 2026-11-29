# Skill routing: can Moss pick the right saved skill?

Written 2026-11-26, before any routing call was made. Changes after the first run go in a dated amendment below, and both
the old and the new numbers stay in the report.

## Question

A user types a request. AppPilot has to pick one of its saved skills, or say that none fits, and read the skill's inputs from
the text. Does Moss do this better than AppPilot's local matcher, at what latency and cost, and which models can do it?

## Material

`dataset.py`, frozen before the first run (its SHA-256 is written into every log):

- 20 skills. Two mirror the executable demo skills (CRM enquiry, expense claim). Eighteen exist only as specifications, so
  this measures **routing only**; nothing is executed. Several are deliberately close to each other.
- 60 requests: 40 that one skill answers (two per skill), 12 near misses (the right kind of record, an action no skill has),
  8 unrelated.
- I wrote the library, the requests and the expected answers. That is a bias: the set is small, synthetic and not a sample of
  real user traffic.

## Arms

- `lexical`: the shipped local matcher (BM25 + trigram + input resolution, same thresholds as the product), no embedder.
- `router:<model>`: Moss Inference function tools (`apppilot/inference/moss_router.py`), one tool per skill, all 20 offered,
  followed by the local grounding check. One system prompt for every model, not tuned on this set. Vendor models run on the
  Moss key with `max_output_tokens` 1024.
- `index:<mode>`: a Moss retrieval index holding one document per skill, queried with the request through the Moss SDK
  (Linux). Run only if the SDK loads and an index can be created on this plan.

In the lexical and router arms the final inputs are what the product would use: `resolve()` over the request, with the router's
grounded arguments taking priority.

## Measures

- Right skill, on the 40 answerable requests.
- False accepts, on the 20 requests no skill answers. A false accept is worse than a miss: it can run the wrong action.
- Wrong skill, on answerable requests (also counts as a wrong action).
- Inputs: of the expected values on correctly routed requests, how many are exactly right; how many extra values appear.
- Values the model proposed that the grounding check rejected.
- Failed calls (HTTP error, cut-off reply), latency p50 and p90 per call, estimated cost from the documented prices.
- For the index arm: top-1 and top-3 on answerable requests, and how well any single score threshold separates answerable
  from unanswerable requests. A threshold picked on this same set is optimistic and is labelled so.

Each router model runs the set once; `moss/fastlane-1` runs it three times to show how much results move between runs.
Spend is capped by the script (default 2 USD estimated).

## Amendment 1 (2026-11-26, after the first sweep, before these runs)

The first sweep ran fastlane three times and every other model once. Two follow-ups, chosen after seeing those results:

1. Two more runs each of `anthropic/claude-haiku-5.5`, `deepseek/deepseek-v4.1-flash` and `qwen/qwen3.8-flash` (cheap models that
   had no false accepts), to see whether one run was luck.
2. `moss/fastlane-1` three times with `temperature` 0, to see whether its variation and false accepts change. The router
   sends no temperature by default, so the first sweep used the service default.

The prompt, tools, dataset and grounding check are unchanged. First-sweep numbers stay in the report.
