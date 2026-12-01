"""Formula and runtime errors."""
from __future__ import annotations

from typing import Iterable


SUPPORTED_FUNCS = (
    "ABS", "REF", "MA", "EMA", "SMA", "CROSS", "HHV", "LLV", "IF", "STRFIND"
)
SUPPORTED_SYNTAX = (
    "赋值 := 与 :", "分号 ;", "注释 { } 与 //",
    "AND / OR / NOT", "比较与四则运算", "括号",
    "C/O/H/L/V 与 CLOSE/OPEN/HIGH/LOW/VOL 别名",
    "ST / STKNAME（名称含 ST/*ST/退 视为 ST）",
)


class FormulaError(Exception):
    """User formula cannot be compiled or evaluated. Exit code 2."""

    def __init__(
        self,
        message: str,
        *,
        line: int | None = None,
        col: int | None = None,
        func: str | None = None,
        hint: str | None = None,
    ) -> None:
        self.line = line
        self.col = col
        self.func = func
        self.hint = hint
        super().__init__(self.format(message))

    def format(self, message: str) -> str:
        loc = ""
        if self.line is not None and self.col is not None:
            loc = f"（第 {self.line} 行第 {self.col} 列）"
        elif self.line is not None:
            loc = f"（第 {self.line} 行）"
        parts = [f"公式错误{loc}：{message}"]
        if self.func:
            parts.append(f"不支持的函数：{self.func}")
        if self.hint:
            parts.append(self.hint)
        else:
            parts.append("已支持的函数：" + ", ".join(SUPPORTED_FUNCS))
            parts.append("已支持的语法：" + "；".join(SUPPORTED_SYNTAX))
            parts.append(
                "扩展方法：在 ths_runner/functions.py 的 FUNCTIONS 中注册同名实现，"
                "并补一条 tests/ 测试后重跑。"
            )
        return "\n".join(parts)


class DataError(Exception):
    """Market data is missing or a source failed. Exit code 1."""
