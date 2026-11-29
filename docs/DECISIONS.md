# DECISIONS (ADR log)

Format: ID · date · decision · why · consequences. Append only; supersede rather than edit.

**ADR-001 · 2026-11-25 · Backend: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 async, Alembic, managed with uv.**
Why: matches spec §5; 3.12 is installed and stable across Playwright/pydantic wheels (3.14 is also present but ecosystem wheel support is less certain). Consequence: aiosqlite for SQLite; asyncpg optional for Postgres.

**ADR-002 · Frontend: Next.js (App Router) + TypeScript strict + Tailwind + TanStack Query, npm.** pnpm not installed; npm avoids an extra prerequisite. Zustand only if cross-page state demands it. Live execution via SSE (simpler than WebSocket, one-directional).

**ADR-003 · Skills are typed YAML/JSON documents (Pydantic model, JSON Schema exported), executed by a deterministic step interpreter — not prompts.** Steps are a closed vocabulary of actions with typed arguments; an LLM may *propose* a skill edit, never execute free-form instructions from skill text. Imported `instructions.md` is display-only, never fed to an agent as authority.

**ADR-004 · Extraction is deterministic and evidence-linked.** Every generated step carries `evidence` (trace event ids). An optional LLM may suggest names/descriptions/parameter labels only; any step without trace evidence fails validation. Implements "never let an LLM invent steps".

**ADR-005 · Retrieval default = BM25 + structured scoring, no vector DB required.** Embedding adapter interface is pluggable (local or provider-based); semantic similarity is one weighted signal and the score breakdown is returned as the explanation. Similarity is never presented as success probability; reliability is a separate historical signal with sample counts.

**ADR-006 · Provider interfaces are Protocols with explicit capability flags** (`supports_trace`, `supports_cancel`, `supports_artifacts`, …). Moss adapters (`providers/moss*.py`, `inference/moss.py`) are written from the public docs, wired only in `api/app.py`, off by default and mock-tested; core never imports them (updated 2026-11-25: docs were obtained).

**ADR-007 · Default runnable path needs no paid credentials**: Playwright provider drives local demo apps; a deterministic rule-based "planner/inferencer" handles NL → skill/params for the demo, behind the `InferenceProvider` interface. Mock provider output is always tagged `provider=mock` in reports and UI.

**ADR-008 · Verification is a separate subsystem from execution** with its own oracle access (e.g. reads demo-app ground-truth/state via the app's HTTP interface, DOM checks via a separate page handle). Reports carry four distinct status fields (agent / provider / observed / verified).

**ADR-009 · Docker artefacts are written but unverified on the dev machine (no Docker).** The non-Docker path is the tested path; this is stated in README and KNOWN_LIMITATIONS until verified in CI.

**ADR-010 · License: MIT** (permissive; matches spec §23 default). Revisit if a dependency forces otherwise.

**ADR-011 · Single-process by default, no Redis.** Background execution via asyncio tasks persisted through the DB task table; restart recovery scans non-terminal tasks and marks irreversible-in-flight ones `NEEDS_INTERVENTION` rather than retrying.

**ADR-012 · Derived output checks compare exactly (`equals`), not `contains`.** Tried `contains` for free-text fields (append-only note lists); the flagship test turned out to be fixed by resetting the sandbox, not by loosening the check, so `contains` was reverted. Trade-off: `equals` can raise a *false failure* when the page legitimately shows older content next to the new value (e.g. a record that already has notes). That fails safe (task is VERIFICATION_FAILED and needs a human) whereas `contains` risks a *false success* ("Escalated" ⊂ "Not escalated"). Authors can add a looser check deliberately in the skill.

**ADR-013 · Evidence is never deleted from under a skill.** A demonstration row is reused (not replaced) on extraction and cannot be deleted while a skill version cites it.

**ADR-014 · Memory is advisory; improvement proposals never self-apply.** Retrieved memories (user/application/skill/history) are shown in the plan and injection-scanned on write and read, but never choose actions, locators or input values — that would reintroduce unreviewed model-style behaviour into deterministic skills. Recurring failures produce *proposals*: a mechanical draft revision (e.g. doubled step timeout) or advice only. Nothing changes live behaviour until the normal lifecycle (validation with independent verification → human approval) passes; that lifecycle is the regression gate.

**ADR-015 · No exploratory agent loop in this release.** Handling a request no skill matches by letting a model explore the app requires a model provider and would produce steps without evidence. Unmatched requests fail honestly (`no_skill_match`); the interface for a future exploratory provider is the existing `ExecutionProvider`.

**ADR-016 · A model may choose the skill; it may not execute or verify (opt-in).** With Moss routing on, Moss Inference picks among saved skills through function tools and proposes input values. A value is kept only if the request states it (or it is one of the input's fixed options); sensitive inputs are never offered; "none" is final; provider errors fall back to local matching. Status, scope, policy, approval and independent verification are unchanged, and skill replay stays deterministic. Why: on a 60-request set the local matcher chose correctly 16/40 and accepted 12/20 unanswerable requests, against 39-40/40 and 0/20 for the default routing model (a set written by the author, on which the model was also chosen: `experiments/routing/`). The retrieval-index alternative was rejected for this job because no score cut separated "no skill fits". Trade-off: request text leaves the machine, and a false accept remains possible, so it is off by default.
