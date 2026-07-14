#!/usr/bin/env bash
set -euo pipefail

ROOT="$(mktemp -d)"
trap 'rm -rf "$ROOT"' EXIT
mkdir -p "$ROOT/scripts" "$ROOT/.venv/bin" "$ROOT/bin"
cp "${RUNNER_UNDER_TEST:?}" "$ROOT/scripts/run_server_report.sh"

cat >"$ROOT/.venv/bin/python" <<'PY'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$TEST_LOG"
if [[ "$*" == *"release_manager.py finalize"* ]]; then
  if [[ "${FINALIZE_FAIL:-0}" == 1 ]]; then
    exit 1
  fi
  exit 0
fi
if [[ "${ALL_FAIL:-0}" == 1 ]]; then
  exit 1
fi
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
export CATDESK_RUNTIME_ROOT="$ROOT/runtime"
PATH="$ROOT/bin:$PATH" "$ROOT/scripts/run_server_report.sh"

grep -Fx 'timeout=600' "$TEST_LOG"
grep -Fx 'timeout=300' "$TEST_LOG"
grep -F -- '-m ashare_us_catalyst.cli --top 5' "$TEST_LOG"
grep -F -- '-m ashare_us_catalyst.cli --top 5 --skip-news' "$TEST_LOG"
grep -F -- 'release_manager.py finalize' "$TEST_LOG" | grep -F -- '--success'

: >"$TEST_LOG"
if ALL_FAIL=1 PATH="$ROOT/bin:$PATH" "$ROOT/scripts/run_server_report.sh"; then
  echo 'runner unexpectedly succeeded' >&2
  exit 1
fi
grep -F -- 'release_manager.py finalize' "$TEST_LOG" | grep -F -- '--failure'

: >"$TEST_LOG"
if FINALIZE_FAIL=1 PATH="$ROOT/bin:$PATH" "$ROOT/scripts/run_server_report.sh"; then
  echo 'runner swallowed finalize failure' >&2
  exit 1
fi
