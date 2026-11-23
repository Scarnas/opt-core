#!/usr/bin/env bash
# The one command that says whether this repo is healthy.
# Run it before starting work and before claiming anything is done.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== invariants =="
uv run python scripts/check_invariants.py

echo
echo "== lint =="
uv run ruff check .

echo
echo "== types (strict) =="
uv run mypy src tests

echo
echo "== tests =="
uv run pytest -q

echo
echo "ALL GREEN"
