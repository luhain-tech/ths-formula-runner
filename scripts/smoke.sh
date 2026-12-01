#!/usr/bin/env bash
# Acceptance smokes against previously verified results.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CACHE="${THS_RUNNER_CACHE:-/workspace/ths-formula-runner-cache}"
PY="$CACHE/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "venv missing; run $ROOT/setup_env.sh first" >&2
  exit 1
fi

echo "=== parse samples ==="
"$PY" "$ROOT/run.py" parse --formula "$ROOT/formulas/bottom_volume.ths"
"$PY" "$ROOT/run.py" parse --formula "$ROOT/formulas/formula6_orig.ths"

echo "=== screen bottom_volume 2026-11-30 ==="
"$PY" "$ROOT/run.py" screen   --formula "$ROOT/formulas/bottom_volume.ths"   --date 2026-11-30   --universe a-share   --name smoke_screen_bottom_volume

echo "=== backtest formula6 orig (expect 0 signals) ==="
"$PY" "$ROOT/run.py" backtest   --formula "$ROOT/formulas/formula6_orig.ths"   --start 2024-12-01   --end 2026-11-30   --universe hs300   --hold 5   --no-state-first-only   --name smoke_bt_formula6_orig

echo "=== backtest formula6 fixed (expect ~3500 signals) ==="
"$PY" "$ROOT/run.py" backtest   --formula "$ROOT/formulas/formula6_fixed.ths"   --start 2024-12-01   --end 2026-11-30   --universe hs300   --hold 5   --no-state-first-only   --name smoke_bt_formula6_fixed

echo "DONE. See $CACHE/runs"
