# Troubleshooting
| Symptom | Cause / fix |
|---|---|
| `uv run pytest` blocked by Application Control | The `.exe` shim is blocked. Use `uv run python -m pytest` (same for ruff, mypy, alembic, playwright). |
| `Executable doesn't exist ... chromium` | `uv run python -m playwright install chromium` |
| UI shows "Failed to fetch" | Backend not on :8000, or `NEXT_PUBLIC_API_URL` / `CORS_ORIGINS` mismatch (the URL is baked in at `npm run build`). |
| Task ends `FAILED` / `no_skill_match` | No ACTIVE skill resembles the request (by design nothing is guessed). Check Skills, or use *Why this skill? (preview)*. |
| Task `WAITING_FOR_INPUT` | A required input was not in the request; answer it in the task panel. |
| Task `NEEDS_INTERVENTION` | Restart recovery, an unverifiable run, or a timeout or cancel after an irreversible step started. Confirm/fail/retry in the panel; retrying after an irreversible step needs explicit acknowledgment (admin only in token mode). A retry never reuses an earlier approval: where approval is required, the task goes back to `WAITING_FOR_APPROVAL`. |
| Validation says "Not promoted: no unseen-input scenario passed" | On non-demo applications supply test inputs, or explicitly accept replay-only (weak) evidence. |
| `VERIFICATION_FAILED` | The independent check disagreed with the run. Open the check results; the page may differ from the skill, or the skill's checks may be too strict (they compare exactly, ADR-012). |
| 429 | Per-user rate limit (`RATE_LIMIT_PER_MINUTE`). |
| UI e2e skipped | Build the frontend and free ports 3000/8000. |
| Browser recording does nothing in Docker | It needs a visible window; use guided demonstrations. |
