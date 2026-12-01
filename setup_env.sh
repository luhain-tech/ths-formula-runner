#!/usr/bin/env bash
# Rebuild venv after a box refresh.
# Source stays with the program; venv + market cache live under the cache root.
#
# Cache root (same rules as ths_runner/paths.py cache_root()):
#   1. $THS_RUNNER_CACHE if set
#   2. /workspace/ths-formula-runner-cache if it exists and is writable,
#      or /workspace is writable (keeps the cloud-box default)
#   3. otherwise $XDG_CACHE_HOME/ths-formula-runner or ~/.cache/ths-formula-runner
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
if [[ -n "${THS_RUNNER_CACHE:-}" ]]; then
  CACHE="$THS_RUNNER_CACHE"
elif [[ -d /workspace/ths-formula-runner-cache && -w /workspace/ths-formula-runner-cache ]]; then
  CACHE="/workspace/ths-formula-runner-cache"
elif [[ -d /workspace && -w /workspace ]]; then
  CACHE="/workspace/ths-formula-runner-cache"
elif [[ -n "${XDG_CACHE_HOME:-}" ]]; then
  CACHE="${XDG_CACHE_HOME}/ths-formula-runner"
else
  CACHE="${HOME}/.cache/ths-formula-runner"
fi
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
echo "cache root: $CACHE"
echo "run examples:"
echo "  $CACHE/.venv/bin/python $ROOT/run.py parse --formula $ROOT/formulas/bottom_volume.ths"
echo "  $CACHE/.venv/bin/python $ROOT/run.py screen --formula $ROOT/formulas/bottom_volume.ths --universe a-share"
echo
echo "market-data cache (reused automatically if present): $CACHE/data"
echo "legacy read-only caches: /workspace/ths-formula-verify/data and /workspace/ths-bottom-volume-screen/data"
echo "outputs: $CACHE/runs"
