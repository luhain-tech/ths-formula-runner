"""Project and cache locations.

Source lives in the assistant persistent store (survives box refresh).
venv and bulky market-data cache live under /workspace and can be rebuilt.
"""
from __future__ import annotations

from pathlib import Path

# Directory that contains run.py (persistent store).
ROOT = Path(__file__).resolve().parent.parent

CACHE_ROOT = Path("/workspace/ths-formula-runner-cache")
VENV = CACHE_ROOT / ".venv"
DATA = CACHE_ROOT / "data"
BARS_RAW = DATA / "bars_raw"
BARS_QFQ = DATA / "bars_qfq"
UNIVERSE_DIR = DATA / "universe"
INDEX_DIR = DATA / "index"
META_DIR = DATA / "meta"
RUNS = CACHE_ROOT / "runs"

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


def ensure_cache_dirs() -> None:
    for p in (DATA, BARS_RAW, BARS_QFQ, UNIVERSE_DIR, INDEX_DIR, META_DIR, RUNS):
        p.mkdir(parents=True, exist_ok=True)
