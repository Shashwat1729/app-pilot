# Contributing

1. Read `docs/ARCHITECTURE.md` and `docs/DECISIONS.md` first; propose a new ADR for any change to a core principle (determinism, evidence-linked steps, independent verification, provider independence).
2. Backend: `uv sync`, then `uv run python -m ruff check .`, `uv run python -m mypy apppilot`, `uv run python -m pytest -q` must all pass. Frontend: `npm run lint`, `npx tsc --noEmit`, `npm run build`.
3. Never fake results or claim a test passed that did not run. Tests that need credentials must be skipped, not mocked into passing.
4. Do not add provider-specific logic to core modules; add an adapter behind `execution/interfaces.py`.
5. Update `CHANGELOG.md` and, if behaviour changes, the docs.
