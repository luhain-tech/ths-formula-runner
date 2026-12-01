"""Project and cache locations.

Source lives with the program (for the assistant, a persistent store).
venv, market-data cache and run outputs live under a cache root that can be rebuilt.

Cache root resolution (shared with setup_env.sh):
  1. Environment variable THS_RUNNER_CACHE, if set
  2. /workspace/ths-formula-runner-cache if that directory already exists and is writable
     (or /workspace itself is writable, so a cloud box still uses the same default)
  3. Otherwise a per-user cache directory ($XDG_CACHE_HOME/ths-formula-runner,
     %LOCALAPPDATA%\\ths-formula-runner on Windows, or ~/.cache/ths-formula-runner)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# Directory that contains run.py.
ROOT = Path(__file__).resolve().parent.parent

CACHE_ENV = "THS_RUNNER_CACHE"
CLOUD_CACHE = Path("/workspace/ths-formula-runner-cache")

# Read-only legacy caches from earlier verification runs. Never write here.
LEGACY_SCREEN = Path("/workspace/ths-bottom-volume-screen")
LEGACY_VERIFY = Path("/workspace/ths-formula-verify")
LEGACY_SCREEN_BARS = LEGACY_SCREEN / "data" / "bars"
LEGACY_SCREEN_UNIVERSE = LEGACY_SCREEN / "data" / "universe.csv"
LEGACY_QFQ = LEGACY_VERIFY / "data" / "stocks_qfq"
LEGACY_RAW = LEGACY_VERIFY / "data" / "stocks_raw"
LEGACY_INDEX = LEGACY_VERIFY / "data" / "index_000300.parquet"
LEGACY_CONS = LEGACY_VERIFY / "data" / "constituents.csv"
LEGACY_VERIFY_META = LEGACY_VERIFY / "data" / "meta.json"

WORKSPACE_WRAPPER = Path("/workspace/ths-formula-runner")


def _is_writable_dir(path: Path) -> bool:
    try:
        return path.is_dir() and os.access(path, os.W_OK)
    except OSError:
        return False


def cache_root() -> Path:
    """Resolve the cache root using the same rules as setup_env.sh."""
    env = os.environ.get(CACHE_ENV, "").strip()
    if env:
        return Path(env).expanduser().resolve()
    if _is_writable_dir(CLOUD_CACHE):
        return CLOUD_CACHE
    workspace = Path("/workspace")
    if _is_writable_dir(workspace):
        return CLOUD_CACHE
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser().resolve() / "ths-formula-runner"
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base).expanduser() / "ths-formula-runner"
    return Path.home() / ".cache" / "ths-formula-runner"


def data_dir() -> Path:
    return cache_root() / "data"


def venv_dir() -> Path:
    return cache_root() / ".venv"


def bars_screen() -> Path:
    """Short unadjusted daily bars used only for screening."""
    return data_dir() / "bars_screen"


def bars_raw() -> Path:
    """Long unadjusted history used for backtests."""
    return data_dir() / "bars_raw"


def bars_qfq() -> Path:
    """Long forward-adjusted history used for backtests."""
    return data_dir() / "bars_qfq"


def universe_dir() -> Path:
    return data_dir() / "universe"


def index_dir() -> Path:
    return data_dir() / "index"


def meta_dir() -> Path:
    return data_dir() / "meta"


def runs_dir() -> Path:
    return cache_root() / "runs"


def ensure_cache_dirs() -> None:
    for p in (
        data_dir(),
        bars_screen(),
        bars_raw(),
        bars_qfq(),
        universe_dir(),
        index_dir(),
        meta_dir(),
        runs_dir(),
    ):
        p.mkdir(parents=True, exist_ok=True)


# Backwards-compatible names. These are resolved at import time; prefer the
# functions above so THS_RUNNER_CACHE changes are visible in tests and late setup.
CACHE_ROOT = cache_root()
VENV = venv_dir()
DATA = data_dir()
BARS_RAW = bars_raw()
BARS_QFQ = bars_qfq()
BARS_SCREEN = bars_screen()
UNIVERSE_DIR = universe_dir()
INDEX_DIR = index_dir()
META_DIR = meta_dir()
RUNS = runs_dir()
