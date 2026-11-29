#!/usr/bin/env bash
# Local CI: the same checks as .github/workflows/ci.yml, run in Docker on your own machine (Linux, macOS, or WSL with Docker).
# Use it when GitHub Actions is unavailable (billing, quota) or before pushing.
#
#   bash scripts/ci_local.sh              # all stages
#   bash scripts/ci_local.sh backend      # or: frontend | compose
#
# It copies the tracked files (your working tree, uncommitted edits included) into a temp dir, so node_modules/.venv/.next from the
# host are never touched. Exit code is non-zero if any stage fails; a summary is printed at the end and written to ci-local.log.
set -u
cd "$(dirname "$0")/.."
STAGES="${*:-backend frontend compose}"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
git ls-files -z | tar --null -T - -cf - | tar -xf - -C "$WORK"
LOG="$PWD/ci-local.log"; : > "$LOG"

run() { # name, command...
  local name="$1"; shift
  echo "=== $name" | tee -a "$LOG"
  if "$@" >>"$LOG" 2>&1; then result=PASS
  elif tail -20 "$LOG" | grep -q "does not exist: not found"; then
    # A forced stop of the Docker daemon (low-memory kill, `wsl --shutdown`) can corrupt the build cache: prune it and retry once.
    echo "    corrupt build cache, pruning and retrying once" | tee -a "$LOG"
    docker builder prune -af >>"$LOG" 2>&1
    if "$@" >>"$LOG" 2>&1; then result=PASS; else result=FAIL; fi
  else result=FAIL; fi
  eval "RESULT_$name=\$result"  # no associative arrays: macOS ships bash 3.2
  echo "    $result" | tee -a "$LOG"
}

backend() {
  docker build -q -t apppilot-ci-backend backend >/dev/null || return 1
  docker run --rm -u root -v "$WORK":/work -w /work/backend -e UV_PROJECT_ENVIRONMENT=/tmp/venv --entrypoint sh apppilot-ci-backend -c '
    set -e
    uv sync --frozen
    uv run python -m ruff check .
    uv run python -m mypy apppilot
    uv run python -m pytest -q'
}

frontend() {
  docker run --rm -v "$WORK":/work -w /work/frontend node:24 sh -c '
    set -e
    npm ci --no-audit --no-fund
    npm run lint
    npm run format:check
    npx tsc --noEmit
    npm run build'
}

compose() {
  ( cd "$WORK" || exit 1
    trap 'docker compose logs --no-color 2>&1 | tail -60; docker compose down -v >/dev/null 2>&1' EXIT  # also after a health timeout
    docker compose up --build -d \
    && for i in $(seq 1 60); do curl -fsS http://127.0.0.1:8000/health >/dev/null && break; sleep 3; [ "$i" = 60 ] && exit 1; done \
    && for i in $(seq 1 40); do curl -fsS -o /dev/null http://127.0.0.1:3000 && break; sleep 3; [ "$i" = 40 ] && exit 1; done \
    && curl -fsS -X POST http://127.0.0.1:8000/api/v1/demo/bootstrap --max-time 600 | grep -q '"passed":true' \
    && curl -fsS http://127.0.0.1:8000/api/v1/skills | grep -q process-enquiry )
}

for s in $STAGES; do
  case "$s" in backend|frontend|compose) run "$s" "$s" ;; *) echo "unknown stage: $s"; exit 2 ;; esac
done
echo; echo "SUMMARY (details: $LOG)"; rc=0
for s in $STAGES; do eval "r=\$RESULT_$s"; echo "  $s: $r"; [ "$r" = PASS ] || rc=1; done
exit $rc
