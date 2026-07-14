#!/usr/bin/env bash
set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

run_report() {
  timeout "$1" .venv/bin/python -m ashare_us_catalyst.cli --top 5 "${@:2}"
}

finalize_release() {
  if [[ -n "${CATDESK_RUNTIME_ROOT:-}" ]]; then
    .venv/bin/python scripts/release_manager.py finalize \
      --root "$CATDESK_RUNTIME_ROOT" --release "$ROOT_DIR" "$1"
    return $?
  fi
  return 0
}

export PYTHONPATH=src
if run_report 600; then
  finalize_release --success || exit $?
  exit 0
fi

echo "Full report failed; retrying without news" >&2
if run_report 300 --skip-news; then
  finalize_release --success || exit $?
  exit 0
fi

finalize_release --failure
exit 1
