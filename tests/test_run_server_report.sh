#!/usr/bin/env bash
set -euo pipefail

ROOT="$(mktemp -d)"
trap 'rm -rf "$ROOT"' EXIT
mkdir -p "$ROOT/scripts" "$ROOT/.venv/bin" "$ROOT/bin"
cp "${RUNNER_UNDER_TEST:?}" "$ROOT/scripts/run_server_report.sh"

cat >"$ROOT/.venv/bin/python" <<'PY'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$TEST_LOG"
if [[ "$*" != *"--skip-news"* ]]; then
  exit 1
fi
PY
chmod +x "$ROOT/.venv/bin/python"

cat >"$ROOT/bin/timeout" <<'TIMEOUT'
#!/usr/bin/env bash
printf 'timeout=%s\n' "$1" >>"$TEST_LOG"
shift
exec "$@"
TIMEOUT
chmod +x "$ROOT/bin/timeout"

export TEST_LOG="$ROOT/calls.log"
PATH="$ROOT/bin:$PATH" "$ROOT/scripts/run_server_report.sh"

grep -Fx 'timeout=600' "$TEST_LOG"
grep -Fx 'timeout=300' "$TEST_LOG"
grep -F -- '-m ashare_us_catalyst.cli --top 5' "$TEST_LOG"
grep -F -- '-m ashare_us_catalyst.cli --top 5 --skip-news' "$TEST_LOG"
