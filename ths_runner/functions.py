"""Vectorized Mai-language functions.

Semantics follow 同花顺 / 麦语言 documented behaviour used in
/workspace/ths-formula-verify:
  MA(X,N)     simple average of last N bars including today
  EMA(X,N)    Y = (2*X + (N-1)*Y') / (N+1), seed Y0=X0
  SMA(X,N,M)  Y = (M*X + (N-M)*Y') / N, seed Y0=X0  (not pandas SMA)
  HHV/LLV     N-bar max/min including today
  REF(X,A)    X lagged A bars
  CROSS(A,B)  previous A < B and current A > B
  IF(C,A,B)   A if C else B
  ABS(X)
  STRFIND(S, SUB, POS)  1-based index, 0 if not found
"""
from __future__ import annotations

from typing import Any, Callable

import numpy as np
import pandas as pd

from .errors import FormulaError


def as_series(x: Any, index: pd.Index | None = None) -> pd.Series:
    if isinstance(x, pd.Series):
        return x
    if isinstance(x, pd.Index):
        return pd.Series(x, index=index)
    if index is None:
        return pd.Series([x])
    return pd.Series(x, index=index)


def _period(n: Any, func: str, line: int | None, col: int | None, min_value: int = 1) -> int:
    if isinstance(n, pd.Series):
        if n.nunique(dropna=True) > 1:
            raise FormulaError(
                f"{func} 的周期参数必须是常数，不能是序列",
                line=line,
                col=col,
                func=func,
            )
        n = n.dropna().iloc[0] if n.notna().any() else n.iloc[0]
    try:
        if n is None or (isinstance(n, float) and not np.isfinite(n)):
            raise ValueError("nan")
        val = int(n)
        if val != float(n):
            # allow 20.0
            if abs(float(n) - val) > 1e-9:
                raise ValueError("not int")
    except (TypeError, ValueError) as e:
        raise FormulaError(
            f"{func} 的周期参数必须是整数，实际为 {n!r}",
            line=line,
            col=col,
            func=func,
        ) from e
    if val < min_value:
        raise FormulaError(
            f"{func} 的周期必须 >= {min_value}，实际为 {val}",
            line=line,
            col=col,
            func=func,
        )
    return val


def fn_ma(x, n, *, line=None, col=None):
    n = _period(n, "MA", line, col)
    s = as_series(x)
    return s.rolling(n, min_periods=n).mean()


def fn_ema(x, n, *, line=None, col=None):
    n = _period(n, "EMA", line, col)
    s = as_series(x).astype(float)
    return s.ewm(span=n, adjust=False).mean()


def fn_sma(x, n, m=1, *, line=None, col=None):
    """Mai-language SMA(X,N,M), not a simple moving average."""
    n = _period(n, "SMA", line, col)
    if isinstance(m, pd.Series):
        if m.nunique(dropna=True) > 1:
            raise FormulaError("SMA 的 M 必须是常数", line=line, col=col, func="SMA")
        m = m.dropna().iloc[0] if m.notna().any() else m.iloc[0]
    try:
        m_val = float(m)
    except (TypeError, ValueError) as e:
        raise FormulaError(f"SMA 的 M 必须是数字，实际为 {m!r}", line=line, col=col, func="SMA") from e
    if n == 0:
        raise FormulaError("SMA 的 N 不能为 0", line=line, col=col, func="SMA")
    s = as_series(x).astype(float)
    return s.ewm(alpha=m_val / n, adjust=False).mean()


def fn_ref(x, a, *, line=None, col=None):
    a = _period(a, "REF", line, col, min_value=0)
    s = as_series(x)
    if a == 0:
        return s.copy()
    return s.shift(a)


def fn_hhv(x, n, *, line=None, col=None):
    n = _period(n, "HHV", line, col)
    s = as_series(x)
    return s.rolling(n, min_periods=n).max()


def fn_llv(x, n, *, line=None, col=None):
    n = _period(n, "LLV", line, col)
    s = as_series(x)
    return s.rolling(n, min_periods=n).min()


def fn_cross(a, b, *, line=None, col=None):
    a = as_series(a)
    b = as_series(b)
    a, b = a.align(b, fill_value=np.nan)
    prev_lt = a.shift(1) < b.shift(1)
    curr_gt = a > b
    return (prev_lt.fillna(False) & curr_gt.fillna(False)).astype(bool)


def fn_abs(x, *, line=None, col=None):
    if isinstance(x, pd.Series):
        return x.abs()
    try:
        return abs(x)
    except TypeError as e:
        raise FormulaError(f"ABS 无法用于该参数：{type(x).__name__}", line=line, col=col, func="ABS") from e


def _as_bool_mask(cond: Any, index: pd.Index | None = None) -> pd.Series | bool:
    if isinstance(cond, pd.Series):
        if cond.dtype == bool:
            return cond.fillna(False).astype(bool)
        return cond.fillna(0).ne(0) & cond.notna()
    if isinstance(cond, (bool, np.bool_)):
        return bool(cond)
    if isinstance(cond, (int, float, np.integer, np.floating)):
        if not np.isfinite(cond):
            return False
        return bool(cond)
    if isinstance(cond, str):
        return False
    return bool(cond)


def fn_if(cond, a, b, *, line=None, col=None):
    mask = _as_bool_mask(cond)
    if isinstance(mask, pd.Series) or isinstance(a, pd.Series) or isinstance(b, pd.Series):
        index = None
        for item in (mask, a, b):
            if isinstance(item, pd.Series):
                index = item.index
                break
        if not isinstance(mask, pd.Series):
            mask = pd.Series(bool(mask), index=index)
        if not isinstance(a, pd.Series):
            a = pd.Series(a, index=index)
        if not isinstance(b, pd.Series):
            b = pd.Series(b, index=index)
        mask, a = mask.align(a, axis=0)
        mask, b = mask.align(b, axis=0)
        return pd.Series(np.where(mask.fillna(False).astype(bool), a, b), index=mask.index)
    return a if mask else b


def fn_strfind(src, sub, pos=1, *, line=None, col=None):
    """1-based STRFIND; 0 if not found.

    `src` may be a scalar string (STKNAME) or a Series of strings.
    """
    if isinstance(pos, pd.Series):
        if pos.nunique(dropna=True) > 1:
            raise FormulaError("STRFIND 的起始位置必须是常数", line=line, col=col, func="STRFIND")
        pos = pos.dropna().iloc[0] if pos.notna().any() else 1
    try:
        start = int(pos)
    except (TypeError, ValueError) as e:
        raise FormulaError(f"STRFIND 起始位置无效：{pos!r}", line=line, col=col, func="STRFIND") from e
    if start < 1:
        start = 1
    if isinstance(sub, pd.Series):
        sub = str(sub.iloc[0])
    else:
        sub = "" if sub is None else str(sub)

    def _find(text: Any) -> int:
        s = "" if text is None or (isinstance(text, float) and not np.isfinite(text)) else str(text)
        # Mai language start is 1-based; convert to 0-based slice.
        idx = s.find(sub, start - 1)
        return 0 if idx < 0 else idx + 1

    if isinstance(src, pd.Series):
        return src.map(_find)
    return _find(src)


FUNCTIONS: dict[str, Callable] = {
    "MA": fn_ma,
    "EMA": fn_ema,
    "SMA": fn_sma,
    "REF": fn_ref,
    "HHV": fn_hhv,
    "LLV": fn_llv,
    "CROSS": fn_cross,
    "ABS": fn_abs,
    "IF": fn_if,
    "STRFIND": fn_strfind,
}

# Builtin identifier aliases (resolved in the evaluator environment).
PRICE_ALIASES = {
    "C": "close",
    "CLOSE": "close",
    "O": "open",
    "OPEN": "open",
    "H": "high",
    "HIGH": "high",
    "L": "low",
    "LOW": "low",
    "V": "volume",
    "VOL": "volume",
    "VOLUME": "volume",
}

SIGNAL_VAR_NAMES = ("选股", "输出", "SIGNAL", "OUTPUT", "XG")


def normalize_name(name: str) -> str:
    return name.upper() if name.isascii() else name
