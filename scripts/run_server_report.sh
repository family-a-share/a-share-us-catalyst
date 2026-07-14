#!/usr/bin/env bash
set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

run_report() {
  timeout "$1" .venv/bin/python -m ashare_us_catalyst.cli --top 5 "${@:2}"
}

export PYTHONPATH=src
if run_report 600; then
  exit 0
fi

echo "Full report failed; retrying without news" >&2
run_report 300 --skip-news
