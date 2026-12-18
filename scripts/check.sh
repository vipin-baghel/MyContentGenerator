#!/usr/bin/env bash
# The full local check, in the order that fails fastest. There is no CI:
# this is what to run before a commit.
set -uo pipefail
cd "$(dirname "$0")/.."

PY=.venv/Scripts/python.exe
LINT=.venv/Scripts/lint-imports.exe
[ -x "$PY" ] || PY=.venv/bin/python
[ -x "$LINT" ] || LINT=.venv/bin/lint-imports

SEP=$("$PY" -c 'import os; print(os.pathsep)' | tr -d '\r')
SRC=""
for pkg in mcg-core mcg-content mcg-produce mcg-web mnp-core mnp-story mnp-produce mnp-web mnp-cli; do
  SRC="${SRC:+$SRC$SEP}packages/$pkg/src"
done
export PYTHONPATH="$SRC"

status=0
step() {
  printf '\n=== %s ===\n' "$1"
  shift
  "$@" || status=1
}

step "ruff"          "$PY" -m ruff check .
step "format"        "$PY" -m ruff format --check .
step "boundaries"    "$LINT" --config .importlinter
step "manhua boundaries" "$LINT" --config manhua/.importlinter
step "tests"         "$PY" -m pytest -m "not live"
if ! (cd manhua && "../$PY" -m pytest -m "not live"); then
  status=1
fi

printf '\n'
if [ $status -eq 0 ]; then
  echo "all checks passed"
else
  echo "FAILED"
fi
exit $status
