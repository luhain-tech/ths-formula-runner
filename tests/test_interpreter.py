#!/usr/bin/env python3
"""Unit tests for the Mai-language subset (synthetic series, no market data)."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ths_runner.errors import FormulaError
from ths_runner.evaluator import evaluate_formula, first_day, is_st_name, lookback_bars
from ths_runner.functions import fn_cross, fn_ema, fn_sma
from ths_runner.parser import parse_formula


def _bars(n=80, seed=1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 10 + np.cumsum(rng.normal(0, 0.2, size=n))
    high = close + rng.uniform(0.05, 0.3, size=n)
    low = close - rng.uniform(0.05, 0.3, size=n)
    open_ = close + rng.normal(0, 0.1, size=n)
    vol = rng.integers(1000, 5000, size=n).astype(float)
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-02", periods=n, freq="B"),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": vol,
        }
    )


def test_ema_matches_formula():
    x = pd.Series([10.0, 11.0, 12.0, 11.5, 13.0])
    n = 3
    y = [x.iloc[0]]
    for i in range(1, len(x)):
        y.append((2 * x.iloc[i] + (n - 1) * y[-1]) / (n + 1))
    got = fn_ema(x, n)
    assert np.allclose(got.values, y)


def test_sma_matches_formula():
    x = pd.Series([10.0, 11.0, 12.0, 11.5, 13.0])
    n, m = 3, 1
    y = [x.iloc[0]]
    for i in range(1, len(x)):
        y.append((m * x.iloc[i] + (n - m) * y[-1]) / n)
    got = fn_sma(x, n, m)
    assert np.allclose(got.values, y)


def test_cross_and_first_day():
    a = pd.Series([1, 2, 3, 2, 4, 5], dtype=float)
    b = pd.Series([2, 2.5, 2.5, 3, 3, 6], dtype=float)
    c = fn_cross(a, b)
    # prev a<b and curr a>b at index 2 (3>2.5, 2<2.5) and index 4 (4>3, 2<3)
    assert list(c.astype(int)) == [0, 0, 1, 0, 1, 0]
    state = pd.Series([False, True, True, False, True])
    assert list(first_day(state).astype(int)) == [0, 1, 0, 0, 1]


def test_assign_colon_and_comments():
    df = _bars()
    prog = parse_formula(
        """
        {block comment}
        // line comment
        MA5:=MA(C,5);
        条件:MA5>MA(C,10);
        选股:条件 AND C>O;
        """
    )
    ev = evaluate_formula(prog, df, name="测试")
    assert ev.output_name == "选股"
    assert ev.signal.dtype == bool
    assert ev.lookback >= 10


def test_hhv_includes_today():
    df = _bars(40)
    ev = evaluate_formula("CLOSE>HHV(CLOSE,20);", df)
    # Once defined, close cannot exceed the window max that includes today.
    defined = df["close"].rolling(20, min_periods=20).max().notna()
    assert not ev.signal[defined].any()
    # Rising series: every bar is a new 20-day high, so CLOSE>=HHV is true.
    n = 30
    rise = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-02", periods=n, freq="B"),
            "open": range(n),
            "high": range(n),
            "low": range(n),
            "close": range(n),
            "volume": [1000.0] * n,
        }
    )
    ev2 = evaluate_formula("CLOSE>=HHV(CLOSE,20);", rise)
    defined2 = rise["close"].rolling(20, min_periods=20).max().notna()
    assert ev2.signal[defined2].all()
    ev3 = evaluate_formula("CLOSE>HHV(CLOSE,20);", rise)
    assert not ev3.signal[defined2].any()


def test_safe_div_zero_range():
    # Constant high=low would make HHV-LLV = 0
    n = 70
    df = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-02", periods=n, freq="B"),
            "open": 10.0,
            "high": 10.0,
            "low": 10.0,
            "close": 10.0,
            "volume": 1000.0,
        }
    )
    ev = evaluate_formula("(C-LLV(L,60))/(HHV(H,60)-LLV(L,60))<0.45;", df)
    # NaN comparison is False, not a crash
    assert ev.signal.iloc[-1] == False  # noqa: E712


def test_nested_ref_ma_lookback():
    prog = parse_formula("MA(C,20)>REF(MA(C,20),10)*0.95;")
    assert lookback_bars(prog) == 30


def test_not_st_and_strfind():
    df = _bars()
    ev = evaluate_formula("NOT(ST);", df, name="建发股份")
    assert ev.signal.all()
    ev2 = evaluate_formula("NOT(ST);", df, name="*ST示例")
    assert not ev2.signal.any()
    ev3 = evaluate_formula("STRFIND(STKNAME,'ST',1)=0;", df, name="退市整理")
    # literal STRFIND('退市整理','ST') is 0, so condition is True;
    # CLI --exclude-st still drops 退市 by name. Documented.
    assert ev3.signal.all()
    ev4 = evaluate_formula("STRFIND(STKNAME,'ST',1)=0;", df, name="*ST示例")
    assert not ev4.signal.any()
    assert is_st_name("退市整理")
    assert is_st_name("*ST华控")
    assert not is_st_name("建发股份")


def test_unsupported_function_errors():
    df = _bars()
    try:
        evaluate_formula("BARSLAST(C>O)=1;", df)
        raise AssertionError("should have raised")
    except FormulaError as e:
        msg = str(e)
        assert "BARSLAST" in msg
        assert "第" in msg
        assert "functions.py" in msg


def test_html_entities_and_fullwidth():
    df = _bars()
    ev = evaluate_formula("C&gt;O AND V&gt;0;", df)
    ev2 = evaluate_formula("C＞O AND V＞0；", df)
    assert ev.signal.equals(ev2.signal)


def test_bottom_volume_parses_and_runs():
    df = _bars(90)
    text = (ROOT / "formulas" / "bottom_volume.ths").read_text(encoding="utf-8")
    ev = evaluate_formula(text, df, name="建发股份")
    assert ev.output_name == "选股"
    assert "区间振幅" in ev.assignments
    assert "当前价位置" in ev.assignments
    assert ev.signal.dtype == bool


def test_macd_style():
    df = _bars(80)
    ev = evaluate_formula(
        """
        DIF:=EMA(CLOSE,12)-EMA(CLOSE,26);
        DEA:=EMA(DIF,9);
        CROSS(DIF,DEA) AND DIF>0;
        """,
        df,
    )
    assert ev.output_name is None or ev.last_value is not None
    assert ev.signal.dtype == bool


def test_if_and_abs():
    df = _bars(30)
    ev = evaluate_formula("IF(C>O,ABS(C-O),0);", df)
    # last value series should be non-negative
    from ths_runner.evaluator import last_values

    # signal is truthy of the numeric series (non-zero)
    assert ev.signal.dtype == bool


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
            print("OK", fn.__name__)
        except Exception as e:
            failed += 1
            print("FAIL", fn.__name__, type(e).__name__, e)
    if failed:
        raise SystemExit(f"{failed} failed")
    print(f"{len(tests)} passed")
