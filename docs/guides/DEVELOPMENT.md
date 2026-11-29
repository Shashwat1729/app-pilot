# Development guide
Requirements: Python 3.12, uv, Node 20+. On Windows hosts that block `.exe` shims, always use `uv run python -m <tool>`. On Linux, install the browser with `playwright install --with-deps chromium`.

```bash
cd backend && uv sync && uv run python -m playwright install chromium
uv run python -m pytest -q                       # ~4 min: real Chromium + HTTP + UI e2e
uv run python -m pytest -q -k "not ui_e2e"       # faster
uv run python -m ruff check . && uv run python -m mypy apppilot
cd ../frontend && npm ci && npm run lint && npm run format:check && npx tsc --noEmit && npm run build
python ../scripts/dev.py                         # both servers (add --prod to serve the built UI)
```
* UI e2e needs `npm run build` done and ports 3000/8000 free; otherwise it is skipped.
* Schema change in `skills/spec.py` → `uv run python ../scripts/export_schema.py` (a test fails on drift).
* DB change → new Alembic revision in `backend/migrations`; `AUTO_CREATE_SCHEMA` is a dev convenience only.
* Layering is tested; keep lower layers free of upward imports (`tests/test_architecture.py`).
* Record non-obvious decisions in `docs/DECISIONS.md`; keep `CHANGELOG.md` honest.
* Commits: conventional and small. Author every commit as the repository owner; no tool or assistant is credited in commit messages or files.

## Running CI without GitHub Actions

GitHub Actions runs `.github/workflows/ci.yml` on every push and pull request. `bash scripts/ci_local.sh` runs the same three stages in Docker on Linux, macOS or WSL: backend (ruff, mypy, pytest), frontend (lint, format check, tsc, build) and compose (build, health, UI, demo bootstrap). Pass `backend`, `frontend` or `compose` to run one stage. It copies the tracked files to a temp dir and writes `ci-local.log`. A full run needs several GB of free memory.

Result on the development machine (2026-11-25, WSL, Docker 29.1.3): backend PASS (ruff, mypy, 106 passed, 1 skipped) and frontend PASS (lint, format check, tsc, build). The compose stage passed on a later run (clean build, health, frontend, demo bootstrap `passed: true`, skill listed) after capping WSL at 5 GB RAM with a swap file on D: (`.wslconfig`), following a corrupt Docker build cache caused by forced daemon stops (the runner now prunes and retries once). With the pure-Python SQLAlchemy below, the full suite also passes on Windows: 107 passed, including the real-browser UI test.

**Windows:** if an Application Control policy blocks SQLAlchemy's compiled extension, install it pure-Python into the venv and run tests with the venv's python (not `uv run`, which re-syncs the compiled wheel):
`DISABLE_SQLALCHEMY_CEXT=1 uv pip install --python .venv/Scripts/python.exe --reinstall-package sqlalchemy --no-binary sqlalchemy sqlalchemy==<locked version>`
