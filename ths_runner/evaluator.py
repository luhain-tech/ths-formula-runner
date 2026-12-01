"""Evaluate a parsed Mai-language program on one stock's OHLCV series."""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from .ast_nodes import Assign, BinOp, Call, Ident, Node, Number, Program, String, UnaryOp
from .errors import FormulaError
from .functions import (
    FUNCTIONS,
    PRICE_ALIASES,
    SIGNAL_VAR_NAMES,
    as_series,
    normalize_name,
)
from .parser import parse_formula


def is_st_name(name: str) -> bool:
    """Name-based ST filter: ST, *ST, SST, 退市, etc. Case-insensitive."""
    if not name:
        return False
    return bool(pd.Series([name]).str.contains(r"ST|退", regex=True, case=False).iloc[0])


def first_day(cond: pd.Series) -> pd.Series:
    """True only on the first bar of a contiguous true run."""
    c = as_bool(cond)
    return c & ~c.shift(1, fill_value=False)


def as_bool(x: Any) -> pd.Series | bool:
    if isinstance(x, pd.Series):
        if x.dtype == bool:
            return x.fillna(False).astype(bool)
        return x.notna() & (x != 0) & x.replace([np.inf, -np.inf], np.nan).notna()
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, float, np.integer, np.floating)):
        if not np.isfinite(x):
            return False
        return x != 0
    return bool(x)


def safe_div(a: Any, b: Any) -> Any:
    a_s = isinstance(a, pd.Series)
    b_s = isinstance(b, pd.Series)
    if a_s or b_s:
        if not a_s:
            a = pd.Series(a, index=b.index)
        if not b_s:
            b = pd.Series(b, index=a.index)
        a, b = a.align(b, fill_value=np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            out = a.astype(float) / b.astype(float)
        return out.replace([np.inf, -np.inf], np.nan)
    try:
        with np.errstate(divide="ignore", invalid="ignore"):
            out = float(a) / float(b)
        if not np.isfinite(out):
            return np.nan
        return out
    except (TypeError, ValueError, ZeroDivisionError):
        return np.nan


def _cmp(op: str, left: Any, right: Any) -> Any:
    if isinstance(left, pd.Series) or isinstance(right, pd.Series):
        if not isinstance(left, pd.Series):
            left = pd.Series(left, index=right.index)
        if not isinstance(right, pd.Series):
            right = pd.Series(right, index=left.index)
        left, right = left.align(right, fill_value=np.nan)
        if op == "<":
            res = left < right
        elif op == ">":
            res = left > right
        elif op == "<=":
            res = left <= right
        elif op == ">=":
            res = left >= right
        elif op == "=":
            res = left == right
        elif op == "<>":
            res = left != right
        else:
            raise FormulaError(f"未知比较运算：{op}")
        return res.fillna(False).astype(bool)
    # scalars; NaN comparisons are False
    try:
        if op == "<":
            res = left < right
        elif op == ">":
            res = left > right
        elif op == "<=":
            res = left <= right
        elif op == ">=":
            res = left >= right
        elif op == "=":
            res = left == right
        elif op == "<>":
            res = left != right
        else:
            raise FormulaError(f"未知比较运算：{op}")
        if res is True or res is False:
            return bool(res)
        if isinstance(res, (bool, np.bool_)):
            return bool(res)
        # numpy bool or nan
        if res is np.True_:
            return True
        if res is np.False_:
            return False
        return bool(res) if pd.notna(res) else False
    except (TypeError, ValueError):
        return False


def _arith(op: str, left: Any, right: Any) -> Any:
    if op == "/":
        return safe_div(left, right)
    if isinstance(left, pd.Series) or isinstance(right, pd.Series):
        if not isinstance(left, pd.Series):
            left = pd.Series(left, index=right.index)
        if not isinstance(right, pd.Series):
            right = pd.Series(right, index=left.index)
        left, right = left.align(right, fill_value=np.nan)
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        raise FormulaError(f"未知算术运算：{op}")
    try:
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
    except TypeError as e:
        raise FormulaError(f"无法对 {type(left).__name__} 与 {type(right).__name__} 做 {op}") from e
    raise FormulaError(f"未知算术运算：{op}")


def lookback_bars(node: Any) -> int:
    """Conservative minimum history needed to evaluate `node` (excluding EMA/SMA warmup)."""
    if isinstance(node, Assign):
        return lookback_bars(node.expr)
    if isinstance(node, Program):
        return max((lookback_bars(s) for s in node.statements), default=0)
    if isinstance(node, (Number, String, Ident)):
        return 0
    if isinstance(node, UnaryOp):
        return lookback_bars(node.expr)
    if isinstance(node, BinOp):
        return max(lookback_bars(node.left), lookback_bars(node.right))
    if isinstance(node, Call):
        name = normalize_name(node.name)
        args = node.args
        arg_lb = [lookback_bars(a) for a in args]
        base = max(arg_lb) if arg_lb else 0
        period = 0
        if name in ("MA", "EMA", "HHV", "LLV") and len(args) >= 2 and isinstance(args[1], Number):
            period = int(args[1].value)
        elif name == "SMA" and len(args) >= 2 and isinstance(args[1], Number):
            period = int(args[1].value)
        elif name == "REF" and len(args) >= 2 and isinstance(args[1], Number):
            period = int(args[1].value)
        elif name == "CROSS":
            period = 1
        return base + period
    return 0


@dataclass
class EvalResult:
    signal: pd.Series
    assignments: dict[str, Any] = field(default_factory=dict)
    output_name: str | None = None
    lookback: int = 0


class Evaluator:
    def __init__(self, program: Program, env: dict[str, Any], index: pd.Index) -> None:
        self.program = program
        self.env = env
        self.index = index
        self.assignments: dict[str, Any] = {}
        self.last_value: Any = None
        self.last_name: str | None = None

    def run(self) -> EvalResult:
        for stmt in self.program.statements:
            if isinstance(stmt, Assign):
                val = self.eval_node(stmt.expr)
                key = normalize_name(stmt.name)
                self.env[key] = val
                self.assignments[stmt.name] = val
                self.last_value = val
                self.last_name = stmt.name
            else:
                self.last_value = self.eval_node(stmt)
                self.last_name = None
        output_name = None
        value = self.last_value
        for cand in SIGNAL_VAR_NAMES:
            key = normalize_name(cand)
            if key in self.env:
                value = self.env[key]
                # original name if assigned with Chinese
                output_name = cand
                for orig in self.assignments:
                    if normalize_name(orig) == key:
                        output_name = orig
                        break
                break
        if output_name is None:
            output_name = self.last_name
        signal = self._to_signal(value)
        return EvalResult(
            signal=signal,
            assignments=self.assignments,
            output_name=output_name,
            lookback=lookback_bars(self.program),
        )

    def _to_signal(self, value: Any) -> pd.Series:
        if isinstance(value, pd.Series):
            return as_bool(value).reindex(self.index).fillna(False).astype(bool)
        flag = bool(as_bool(value))
        return pd.Series(flag, index=self.index, dtype=bool)

    def eval_node(self, node: Node) -> Any:
        if isinstance(node, Number):
            return node.value
        if isinstance(node, String):
            return node.value
        if isinstance(node, Ident):
            return self._lookup(node)
        if isinstance(node, UnaryOp):
            val = self.eval_node(node.expr)
            if node.op == "+":
                return val
            if node.op == "-":
                if isinstance(val, pd.Series):
                    return -val
                return -val
            if node.op == "NOT":
                b = as_bool(val)
                if isinstance(b, pd.Series):
                    return ~b
                return not b
            raise FormulaError(f"未知一元运算：{node.op}", line=node.line, col=node.col)
        if isinstance(node, BinOp):
            if node.op in ("AND", "OR"):
                left = as_bool(self.eval_node(node.left))
                right = as_bool(self.eval_node(node.right))
                if isinstance(left, pd.Series) or isinstance(right, pd.Series):
                    if not isinstance(left, pd.Series):
                        left = pd.Series(bool(left), index=self.index)
                    if not isinstance(right, pd.Series):
                        right = pd.Series(bool(right), index=self.index)
                    left, right = left.align(right, fill_value=False)
                    if node.op == "AND":
                        return left.astype(bool) & right.astype(bool)
                    return left.astype(bool) | right.astype(bool)
                return (left and right) if node.op == "AND" else (left or right)
            left = self.eval_node(node.left)
            right = self.eval_node(node.right)
            if node.op in ("<", ">", "<=", ">=", "=", "<>"):
                return _cmp(node.op, left, right)
            return _arith(node.op, left, right)
        if isinstance(node, Call):
            return self._call(node)
        raise FormulaError(f"无法求值的节点：{type(node).__name__}")

    def _lookup(self, node: Ident) -> Any:
        key = normalize_name(node.name)
        if key in self.env:
            return self.env[key]
        raise FormulaError(
            f"未定义的变量或字段：{node.name}",
            line=node.line,
            col=node.col,
            hint=(
                "可用字段：C/CLOSE、O/OPEN、H/HIGH、L/LOW、V/VOL/VOLUME、ST、STKNAME。"
                "请先用 := 或 : 赋值，再引用该变量。"
            ),
        )

    def _call(self, node: Call) -> Any:
        fname = normalize_name(node.name)
        func = FUNCTIONS.get(fname)
        if func is None:
            raise FormulaError(
                f"不支持的函数 {node.name}()",
                line=node.line,
                col=node.col,
                func=node.name,
            )
        args = [self.eval_node(a) for a in node.args]
        sig = inspect.signature(func)
        # count positional params excluding keyword-only line/col
        n_pos = sum(
            1
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        # defaults allowed
        min_pos = sum(
            1
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            and p.default is inspect.Parameter.empty
        )
        if len(args) < min_pos or len(args) > n_pos:
            raise FormulaError(
                f"{node.name}() 参数个数应为 {min_pos}"
                + (f"–{n_pos}" if n_pos != min_pos else "")
                + f"，实际为 {len(args)}",
                line=node.line,
                col=node.col,
                func=node.name,
            )
        try:
            return func(*args, line=node.line, col=node.col)
        except FormulaError:
            raise
        except Exception as e:
            raise FormulaError(
                f"函数 {node.name}() 计算失败：{e}",
                line=node.line,
                col=node.col,
                func=node.name,
            ) from e


def make_env(df: pd.DataFrame, *, name: str = "", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build the starting identifier environment for one stock."""
    env: dict[str, Any] = {}
    for alias, col in PRICE_ALIASES.items():
        if col in df.columns:
            env[alias] = df[col]
    env["ST"] = is_st_name(name)
    env["STKNAME"] = name or ""
    env["NAME"] = name or ""
    env["STOCKNAME"] = name or ""
    if extra:
        for k, v in extra.items():
            env[normalize_name(k)] = v
    return env


def evaluate_formula(
    program: Program | str,
    df: pd.DataFrame,
    *,
    name: str = "",
    extra: dict[str, Any] | None = None,
) -> EvalResult:
    if isinstance(program, str):
        program = parse_formula(program)
    env = make_env(df, name=name, extra=extra)
    ev = Evaluator(program, env, df.index)
    return ev.run()


def last_values(assignments: dict[str, Any], loc: Any | None = None) -> dict[str, Any]:
    """Scalar snapshot of assigned intermediates at `loc` (default: last bar)."""
    out: dict[str, Any] = {}
    for k, v in assignments.items():
        if isinstance(v, pd.Series):
            if v.empty:
                out[k] = None
                continue
            val = v.iloc[-1] if loc is None else (v.loc[loc] if loc in v.index else v.iloc[-1])
            if isinstance(val, (bool, np.bool_)):
                out[k] = bool(val)
            elif isinstance(val, (int, np.integer)):
                out[k] = int(val)
            elif isinstance(val, (float, np.floating)):
                out[k] = None if not np.isfinite(val) else float(val)
            else:
                out[k] = val
        else:
            if isinstance(v, (bool, np.bool_)):
                out[k] = bool(v)
            elif isinstance(v, (float, np.floating)):
                out[k] = None if not np.isfinite(v) else float(v)
            else:
                out[k] = v
    return out
