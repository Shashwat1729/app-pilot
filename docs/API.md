# API overview
Interactive reference: `GET /docs` (OpenAPI). Base path `/api/v1`. Errors: `{"error": {"code", "message", "details"}}`. Auth: none in `local` mode; `Authorization: Bearer <token>` in `token` mode.

| Area | Endpoints |
|---|---|
| Tasks | `POST /tasks` (`Idempotency-Key` supported), `GET /tasks`, `GET /tasks/{id}`, `/events`, `/stream` (SSE), `POST /tasks/{id}/input`, `/cancel`, `/intervention`, `POST /tasks/match` (explainable preview) |
| Approvals | `GET /approvals`, `POST /approvals/{id}/decision` |
| Skills | `GET /skills`, `/skills/{slug}`, `/skills/versions/{id}`, `PUT` (drafts only), `POST …/revision`, `…/validate`, `…/approve`, `…/activate`, `…/reject`, `POST /skills/{slug}/disable|enable|rollback`, `DELETE`, `GET …/diff`, `…/export`, `POST /skills/import` (raw bytes) |
| Learning | `POST /demonstrations` (browser), `…/{id}/stop`, `POST /demonstrations/guided`, `…/{id}/extract`, `…/{id}/trace`, `POST /demo/bootstrap` |
| Applications | CRUD at `/applications` |
| Other | `/providers`, `PUT /providers/{name}/config`, `/settings`, `POST /tokens` (expires after `expires_in_days`, default 90), `DELETE /tokens/{user_id}` (revoke),  `/analytics/summary`, `/failures`, `/memory` (`GET`, `POST`, `DELETE /memory/{id}`, `GET /memory/recall`), `GET /improvements`, `POST /improvements/generate`, `GET /skills-schema`, `GET /signing/key`, `/audit`; `GET /health`, `/health/ready` |

Task states: CREATED → PLANNING → (WAITING_FOR_INPUT | WAITING_FOR_APPROVAL) → RUNNING → VERIFYING → COMPLETED | FAILED | VERIFICATION_FAILED | TIMED_OUT | CANCELLED | NEEDS_INTERVENTION.

**Task states.** A timed-out or cancelled run in which an irreversible step had started ends in `NEEDS_INTERVENTION` instead of `TIMED_OUT` or `CANCELLED`; cancelling during `VERIFYING` returns a conflict. Terminal: `COMPLETED`, `FAILED`, `CANCELLED`, `TIMED_OUT`, `VERIFICATION_FAILED`. Paused (needs a person): `WAITING_FOR_INPUT`, `WAITING_FOR_APPROVAL`, `NEEDS_INTERVENTION`.
