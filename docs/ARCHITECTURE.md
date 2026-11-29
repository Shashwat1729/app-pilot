# ARCHITECTURE

Status: implemented and tested. Rationale lives in `DECISIONS.md`.

```mermaid
flowchart LR
  UI[Next.js UI] -->|REST + SSE| API[FastAPI /api/v1]
  API --> ORCH[Orchestrator
state machine, approvals, recovery]
  ORCH --> SK[Skills
spec, lifecycle, matching, packages]
  ORCH --> EX[Execution
Provider interface]
  EX --> PW[Playwright provider]
  EX -.not configured.-> MOSS[Moss adapters - optional, mock-tested]
  ORCH --> VER[Verification
fresh browser context]
  API --> LRN[Learning
extraction, validation, improvement]
  LRN --> OBS[Observation
recorder, guided demos]
  PW --> OBS
  VER --> OBS
  OBS --> APPS[(Target apps / demo apps + oracles)]
  ORCH --> DB[(SQLite / SQLAlchemy)]
  SK --> DB
```

## Modules and dependency direction
Lower layers never import higher ones. This is **enforced by `tests/test_architecture.py`** (forbidden-import table + package cycle detection), which runs in CI with the rest of the suite.

```
api ─▶ orchestrator ─▶ skills, execution, verification, memory, learning-support
learning ─▶ traces, skills, execution, verification, observation
execution, verification ─▶ observation, skills(spec), core
observation ─▶ traces, core        skills ─▶ db, core        db ─▶ core        core: leaf
```
Concrete providers are wired by dependency injection in the app factory (`api/app.py`); core logic only sees `execution.interfaces`.

## Key data flows
1. **Learn**: browser/guided demonstration → `Trace` (observation, action, result kept separate) → redaction → deterministic extractor → draft skill (every step cites trace evidence) → validation on unseen records in a resettable sandbox with independent verification and ground-truth comparison → `TESTED` → human approval → `ACTIVE`.
2. **Execute**: request → hybrid skill matching (BM25 + trigram + priors, optional embeddings; relevance floor) → parameter resolution (asks if missing) → permission/risk policy → approval for HIGH/irreversible steps → run with checkpoints → independent verification → report. Unmatched requests fail honestly (`no_skill_match`).
3. **Verify**: a fresh browser context re-reads the end state. Agent-reported, provider-reported, observed and verified are four separate facts.
4. **Improve**: failures are classified and clustered per skill step; recurring clusters produce proposals (advice, plus a draft revision for timeouts). A draft changes nothing until validated and approved (ADR-014).

## Task state machine
`CREATED → PLANNING → WAITING_FOR_INPUT / WAITING_FOR_APPROVAL → RUNNING → VERIFYING → COMPLETED`; terminal: `COMPLETED, FAILED, CANCELLED, TIMED_OUT, VERIFICATION_FAILED`; `NEEDS_INTERVENTION` is a paused state (a human can confirm, fail or retry it; a retry of a skill that needs approval waits in `WAITING_FOR_APPROVAL` for a new one). The transition table is data; every transition is an `execution_event`.

## Storage
SQLite via async SQLAlchemy with Alembic migrations (Postgres-compatible types; Postgres untested). Screenshots/traces live on the filesystem under `DATA_DIR`; the DB keeps references and hashes. Skill versions are immutable once past DRAFT.

## Security layers
Per-application permission grants + domain allow-list → risk classifier per step → approval gate → hash-chained audit log. Page text, imported skills and memories are untrusted data and are never executed as instructions. Imported `.skill` packages are drafts that need explicit review.

## Extension points
`ExecutionProvider`, `InferenceProvider`, `EmbeddingProvider`, `ApplicationAdapter`. See `docs/guides/EXTENDING.md`.

## Implemented safety invariants (tested)
* Irreversible/HIGH steps need a per-run approval; a step that may have run is persisted *before* it runs, so a crash never causes a silent double execution (`tests/test_hardening.py`).
* Skill selection requires textual relevance, not just priors.
* Validation never invents records or auto-approves risky steps outside a demo sandbox.
* `COMPLETED` implies independent verification, or an explicit human confirmation recorded as unverified.
