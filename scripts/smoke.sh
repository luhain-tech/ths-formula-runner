#!/usr/bin/env bash
# Acceptance smokes against previously verified results.
# Dates are pinned so the run is reproducible; everyday backtest defaults
# now use the latest complete session and about one year earlier.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# Prefer the explicit env var; otherwise reuse the cloud-box cache if present.
if [[ -n "${THS_RUNNER_CACHE:-}" ]]; then
  CACHE="$THS_RUNNER_CACHE"
elif [[ -d /workspace/ths-formula-runner-cache ]]; then
  CACHE="/workspace/ths-formula-runner-cache"
else
  CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/ths-formula-runner"
fi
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
