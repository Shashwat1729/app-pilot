# Features

## Compared with a typical browser agent

| Typical browser agent | AppPilot |
|---|---|
| Re-plans with a model on every run | Runs a **deterministic, reviewed skill**; a model never invents steps |
| "Task complete" is whatever the agent says | **Done = observed** by an independent check; claimed, provider-reported, observed and verified are separate facts |
| Risky clicks happen mid-loop | **HIGH-risk / irreversible steps need approval**, are never auto-retried, and fail closed on unknown domains |
| Knowledge lives in a prompt | Skills are **versioned, tested, diffable, rollback-able** and exportable as signed `.skill` packages |
| Needs a paid model key to try | **Runs fully locally** (Playwright + SQLite); model and Moss providers are optional adapters |

This table describes AppPilot's design against a plain agent loop, not against any particular product.

## What is in the box

- **Learn**: browser-mode recording (Alt+click marks an output) or guided demonstrations; traces are inspectable.
- **Skills**: lifecycle `DRAFT → TESTED → APPROVED → ACTIVE`, draft editor, version diff, rollback, delete, `.skill` import/export with integrity hashes and optional Ed25519 signatures. Imports are always untrusted drafts.
- **Assistant**: hybrid matching (BM25 + trigram + priors, optional embeddings) that explains why a skill was chosen and asks for missing inputs. With Moss routing on, it also shows what the router decided.
- **Verification**: fresh browser context, DOM/URL/text/probe checks, optional semantic check, ground-truth oracle on the demo apps. Mock output can never verify.
- **Safety**: per-application domain and permission grants, approvals for risky steps, restart recovery that refuses to repeat an irreversible step, prompt-injection scanning (best-effort), secret redaction, hash-chained audit log, rate limiting, token roles.
- **Learning from failure**: failures are classified and clustered; improvements are proposals that need re-validation and approval, never silent edits.
- **Inbox**: a folder of receipt photos or a CSV is entered into a taught form, once each, on a schedule: local OCR, ambiguous items go to a review list, SHA-256 ledger, optional Moss category suggestions. See [the guide](guides/INBOX.md).
- **Demo apps**: five deterministic apps (CRM, catalogue, project manager, knowledge portal, expense claims) with `__oracle` ground-truth endpoints and reset hooks, including a deliberate prompt-injection string and HIGH-risk actions.
- **Moss (optional, off by default)**: skill routing and argument reading through Inference function tools, advisory memory retrieval, an Inference provider (semantic check, inbox categories) and a Tasks adapter that is not yet part of the app's task flow. Mock-tested, with live runs on 2026-11-25 to 2026-11-28. What each part sends, and what was only mock-tested: [Moss integration](integrations/MOSS_INTEGRATION.md).

## Measured numbers

Produced by scripts in this repo on the bundled demo apps. They are small, local and synthetic, and not comparable to published benchmarks. Method and raw results: [benchmarks](benchmarks/README.md).

- Demo CRM benchmark: 7/7 runs verified and matching ground truth; mean 2.2 s per run; teaching took about 3.6 s.
- Skill matching on 51 requests / 6 skills ([dataset](../datasets)): top-1 0.944, MRR 0.958, negative rejection 0.90.
- Reproduce: `cd backend && uv run python -m benchmarks.demo_benchmark 7`.
- Versus a generic agent loop (10 runs each, oracle-scored, Moss reply cache off; protocol written before the first runs, two dated amendments): [comparison results](../experiments/comparison/RESULTS.md). Fully correct: loop 0/10, loop with checklist prompt 1/10, taught skill 10/10. One synthetic task and one small model: an existence result, not a ranking of agents.
- Receipts to form (synthetic receipts, local OCR, rules only): 0 wrong submissions in 32 on the dev and held-out sets, 4 parked for a person (the held-out receipts reuse the dev set's merchants and template): [document results](../experiments/documents/RESULTS.md).
