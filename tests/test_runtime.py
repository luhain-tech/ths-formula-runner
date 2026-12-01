#!/usr/bin/env python3
"""Tests for cache paths, coverage checks, dates, parse, limits, and CLI."""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ths_runner.backtest import merge_qfq_raw, reconstruct_official_preclose
from ths_runner.cli import build_parser, main
from ths_runner.data import (
    _index_needs_refresh,
    asof_memo_is_fresh,
    fetched_same_shanghai_day,
    hist_cache_ok,
    hist_fetch_start,
    normalize_ak_bars,
    resolve_backtest_window,
    screen_cache_ok,
)
from ths_runner.errors import DataError, FormulaError
from ths_runner.evaluator import evaluate_formula
from ths_runner.parser import parse_formula
from ths_runner.paths import cache_root


TZ = ZoneInfo("Asia/Shanghai")


def _bars(n: int, start: str, last_close_gap: bool = False) -> pd.DataFrame:
    dates = pd.bdate_range(start, periods=n)
    close = 10.0 + np.arange(n, dtype=float)
    return pd.DataFrame(
        {
            "date": dates,
            "open": close,
            "high": close + 0.1,
            "low": close - 0.1,
            "close": close,
            "volume": 1000.0,
        }
    )


def test_cache_root_respects_env(tmp_path):
    prev = os.environ.get("THS_RUNNER_CACHE")
    os.environ["THS_RUNNER_CACHE"] = str(tmp_path / "my-cache")
    try:
        got = cache_root()
        assert got == (tmp_path / "my-cache").resolve()
    finally:
        if prev is None:
            os.environ.pop("THS_RUNNER_CACHE", None)
        else:
            os.environ["THS_RUNNER_CACHE"] = prev


def test_screen_cache_ok_rejects_short_file_without_meta():
    df = _bars(80, "2026-06-01")
    asof = str(df["date"].max().date())
    # 80 bars, need 200, no metadata saying we already asked for 200.
    assert screen_cache_ok(df, asof=asof, required_bars=200, requested_datalen=250) is False
    # Enough bars: OK
    assert screen_cache_ok(df, asof=asof, required_bars=60, requested_datalen=120) is True
    # Stale: last date before asof
    assert screen_cache_ok(df, asof="2026-12-01", required_bars=60) is False
    # Short but previous fetch already requested enough (listing is genuinely short)
    assert screen_cache_ok(
        df, asof=asof, required_bars=200, requested_datalen=250, meta={"datalen": 250}
    ) is True


def test_hist_cache_ok_rejects_short_window():
    # ~120 business days starting mid-2025 cannot cover a 2024-12 start.
    df = _bars(120, "2025-06-02")
    assert hist_cache_ok(df, start="2024-06-01", end="2026-11-30") is False
    long_df = _bars(600, "2023-01-03")
    # end later than last bar, no fetch_end meta
    last = str(long_df["date"].max().date())
    assert hist_cache_ok(long_df, start="2024-06-01", end="2099-01-01") is False
    assert hist_cache_ok(long_df, start="2024-06-01", end=last) is True
    # Listed later, but we already fetched from the requested start
    late = _bars(50, "2025-12-01")
    end = str(late["date"].max().date())
    assert hist_cache_ok(late, start="2024-06-01", end=end) is False
    assert hist_cache_ok(
        late, start="2024-06-01", end=end, meta={"fetch_start": "2024-06-01", "fetch_end": end}
    ) is True


def test_hist_fetch_start_depends_on_window_not_hardcoded_2022():
    start = hist_fetch_start("2025-12-01", min_bars=120, lookback=60)
    assert start < "2025-12-01"
    assert start != "2022-01-01"
    # About 120*2+30 = 270 days earlier
    assert pd.Timestamp("2025-12-01") - pd.Timestamp(start) >= pd.Timedelta(days=200)
    # Earlier signal start should pull an even earlier hist start (not clamped to 2022)
    early = hist_fetch_start("2020-06-01", min_bars=120, lookback=0)
    assert early < "2020-06-01"
    assert early.startswith("2019") or early.startswith("2018") or early < "2020-01-01"


def test_resolve_backtest_window_year_back():
    start, end = resolve_backtest_window(None, "2026-11-30")
    assert end == "2026-11-30"
    assert start == "2025-11-30"
    start2, end2 = resolve_backtest_window("2024-12-01", "2026-11-30")
    assert (start2, end2) == ("2024-12-01", "2026-11-30")
    try:
        resolve_backtest_window("2026-12-01", "2026-11-30")
        raise AssertionError("should have raised")
    except DataError:
        pass


def test_parse_rejects_unregistered_functions():
    try:
        parse_formula("BARSLAST(C>O)=1;")
        raise AssertionError("should have raised")
    except FormulaError as e:
        msg = str(e)
        assert "BARSLAST" in msg
    try:
        parse_formula("COUNT(C>O,5)>=3;")
        raise AssertionError("should have raised")
    except FormulaError as e:
        assert "COUNT" in str(e)
    # Still parses implemented functions
    prog = parse_formula("MA(C,5)>REF(C,1);")
    assert len(prog.statements) == 1


def test_equals_is_still_comparison():
    """Do not treat '=' as assignment (official 同花顺 does; this program does not)."""
    df = _bars(30, "2024-01-02")
    ev = evaluate_formula("STRFIND(STKNAME,'ST',1)=0;", df, name="建发股份")
    assert ev.signal.all()
    try:
        evaluate_formula("A=MA(C,5); A>0;", df)
        raise AssertionError("A=MA(C,5) must not assign")
    except FormulaError as e:
        assert "A" in str(e)


def test_official_preclose_on_ex_rights_day():
    # Day 0-1 ordinary; day 2 is a 10-for-10 split: raw halves, qfq stays continuous.
    dates = pd.to_datetime(["2024-06-03", "2024-06-04", "2024-06-05", "2024-06-06"])
    raw_close = pd.Series([20.0, 20.0, 10.2, 10.3], index=dates)
    qfq_close = pd.Series([10.0, 10.0, 10.2, 10.3], index=dates)
    pre = reconstruct_official_preclose(raw_close, qfq_close)
    # Ex-rights day: official preclose is 10, not 20.
    assert abs(float(pre.iloc[2]) - 10.0) < 1e-9
    # Ordinary day: matches previous raw close.
    assert abs(float(pre.iloc[3]) - 10.2) < 1e-9


def test_merge_prefers_source_preclose():
    dates = pd.to_datetime(["2024-06-03", "2024-06-04", "2024-06-05"])
    qfq = pd.DataFrame(
        {
            "date": dates,
            "open": [10.0, 10.0, 10.1],
            "high": [10.1, 10.1, 10.2],
            "low": [9.9, 9.9, 10.0],
            "close": [10.0, 10.0, 10.1],
            "volume": 1000.0,
        }
    )
    raw = qfq.copy()
    raw["open"] = [20.0, 20.0, 10.1]
    raw["high"] = [20.1, 20.1, 10.2]
    raw["low"] = [19.9, 19.9, 10.0]
    raw["close"] = [20.0, 20.0, 10.1]
    raw["preclose"] = [19.9, 20.0, 10.0]  # official reference on ex-day is 10
    merged = merge_qfq_raw(qfq, raw)
    assert merged["preclose_source"].iloc[2] == "source_preclose"
    assert abs(float(merged["official_preclose"].iloc[2]) - 10.0) < 1e-9
    # Open 10.1 vs official preclose 10 is +1%, not a 50% crash vs raw 20.
    assert abs(float(merged["official_open_pct"].iloc[2]) - 1.0) < 1e-6


def test_normalize_keeps_preclose_and_pct():
    raw = pd.DataFrame(
        {
            "日期": ["2024-01-02", "2024-01-03"],
            "开盘": [10.0, 10.1],
            "最高": [10.2, 10.3],
            "最低": [9.9, 10.0],
            "收盘": [10.1, 10.2],
            "成交量": [1000, 1100],
            "前收盘": [10.0, 10.1],
            "涨跌幅": [1.0, 0.99],
        }
    )
    out = normalize_ak_bars(raw, "600000")
    assert "preclose" in out.columns
    assert "pct_chg" in out.columns
    assert float(out["preclose"].iloc[0]) == 10.0


def test_asof_memo_freshness():
    morning = datetime(2026, 12, 1, 10, 0, tzinfo=TZ)
    afternoon = datetime(2026, 12, 1, 16, 0, tzinfo=TZ)
    next_day = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)
    pre = {"asof": "2026-11-30", "checked_at": morning.isoformat(timespec="seconds"), "past_close": False}
    post = {"asof": "2026-12-01", "checked_at": afternoon.isoformat(timespec="seconds"), "past_close": True}
    assert asof_memo_is_fresh(pre, morning) is True
    assert asof_memo_is_fresh(pre, afternoon) is False  # must re-check after close
    assert asof_memo_is_fresh(post, afternoon) is True
    assert asof_memo_is_fresh(post, next_day) is False
    assert fetched_same_shanghai_day(morning.isoformat(), afternoon) is True
    assert fetched_same_shanghai_day(morning.isoformat(), next_day) is False


def test_cli_parse_exit_code_for_unsupported(capsys=None):
    code = main(["parse", "--formula-text", "EVERY(C>O,5);"])
    assert code == 2


def test_cli_include_suspended_errors():
    code = main(
        [
            "screen",
            "--formula-text",
            "C>O;",
            "--include-suspended",
            "--date",
            "2026-11-30",
        ]
    )
    assert code == 1


def test_index_needs_refresh_after_close():
    morning = datetime(2026, 12, 1, 10, 0, tzinfo=TZ)
    afternoon = datetime(2026, 12, 1, 16, 0, tzinfo=TZ)
    df = _bars(10, "2026-11-17")
    # last bar 2026-11-30, before today's close, fetched this morning: do not refresh yet
    meta_am = {"fetched_at": morning.isoformat(timespec="seconds"), "past_close": False}
    assert _index_needs_refresh(df, meta_am, morning) is False
    # After close, a pre-close fetch is stale even if it is the same calendar day.
    assert _index_needs_refresh(df, meta_am, afternoon) is True
    # Already fetched after close and source still ends 2026-11-30: do not loop-refresh.
    meta_pm = {"fetched_at": afternoon.isoformat(timespec="seconds"), "past_close": True}
    assert _index_needs_refresh(df, meta_pm, afternoon) is False
    # Cross-day: yesterday's fetch is stale.
    assert _index_needs_refresh(df, meta_pm, datetime(2026, 12, 2, 10, 0, tzinfo=TZ)) is True


def test_cli_backtest_defaults_are_dynamic():
    parser = build_parser()
    ns = parser.parse_args(["backtest", "--formula-text", "C>O;"])
    assert ns.start is None
    assert ns.end is None


# Minimal shim so this file can run without pytest.
def _run():
    import inspect

    g = globals()
    tests = [v for k, v in list(g.items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        sig = inspect.signature(fn)
        kwargs = {}
        if "tmp_path" in sig.parameters:
            import tempfile
            from pathlib import Path as P

            tmp = P(tempfile.mkdtemp())
            kwargs["tmp_path"] = tmp
        try:
            fn(**kwargs)
            print("OK", fn.__name__)
        except Exception as e:
            failed += 1
            print("FAIL", fn.__name__, type(e).__name__, e)
    if failed:
        raise SystemExit(f"{failed} failed")
    print(f"{len(tests)} passed")


if __name__ == "__main__":
    _run()
