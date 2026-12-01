#!/usr/bin/env bash
# Rebuild venv after a box refresh.
# Source stays in the persistent store; venv + market cache live under /workspace.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
CACHE="${THS_RUNNER_CACHE:-/workspace/ths-formula-runner-cache}"
PYTHON="${PYTHON:-python3}"

mkdir -p "$CACHE"
if [[ ! -x "$CACHE/.venv/bin/python" ]]; then
  echo "creating venv at $CACHE/.venv"
  "$PYTHON" -m venv "$CACHE/.venv"
fi
"$CACHE/.venv/bin/pip" install -U pip setuptools wheel
"$CACHE/.venv/bin/pip" install -r "$ROOT/requirements.txt"
echo
echo "venv ready: $CACHE/.venv/bin/python"
echo "run examples:"
echo "  $CACHE/.venv/bin/python $ROOT/run.py parse --formula $ROOT/formulas/bottom_volume.ths"
echo "  $CACHE/.venv/bin/python $ROOT/run.py screen --formula $ROOT/formulas/bottom_volume.ths --date 2026-11-30 --universe a-share"
echo
echo "market-data cache (reused automatically if present): $CACHE/data"
echo "legacy read-only caches: /workspace/ths-formula-verify/data and /workspace/ths-bottom-volume-screen/data"
echo "outputs: $CACHE/runs"
