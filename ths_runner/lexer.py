"""Lexer for a Tonghuashun / Mai-language subset."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

from .errors import FormulaError

# Full-width punctuation often appears in pasted formulas.
_FULLWIDTH = str.maketrans({
    "：": ":",
    "；": ";",
    "，": ",",
    "（": "(",
    "）": ")",
    "＋": "+",
    "－": "-",
    "＊": "*",
    "／": "/",
    "＜": "<",
    "＞": ">",
    "＝": "=",
    "！": "!",
})

KEYWORDS = {"AND": "AND", "OR": "OR", "NOT": "NOT"}


@dataclass
class Token:
    typ: str
    value: str
    line: int
    col: int


def preprocess(text: str) -> str:
    if text is None:
        raise FormulaError("公式为空")
    # Strip UTF-8 BOM and unescape HTML entities (&gt; &lt; &amp;).
    text = text.lstrip("\ufeff")
    if "&" in text:
        text = html.unescape(text)
    return text.translate(_FULLWIDTH)


def _is_ident_start(ch: str) -> bool:
    return ch.isalpha() or ch == "_" or "\u4e00" <= ch <= "\u9fff" or ch == "〇"


def _is_ident_cont(ch: str) -> bool:
    return _is_ident_start(ch) or ch.isdigit()


def tokenize(text: str) -> list[Token]:
    src = preprocess(text)
    tokens: list[Token] = []
    i = 0
    n = len(src)
    line = 1
    col = 1

    def mark() -> tuple[int, int]:
        return line, col

    def advance(k: int = 1) -> None:
        nonlocal i, line, col
        for _ in range(k):
            if i < n and src[i] == "\n":
                line += 1
                col = 1
            else:
                col += 1
            i += 1

    while i < n:
        ch = src[i]
        if ch in " \t\r\n":
            advance()
            continue
        # { block comment }
        if ch == "{":
            sl, sc = mark()
            advance()
            closed = False
            while i < n:
                if src[i] == "}":
                    advance()
                    closed = True
                    break
                advance()
            if not closed:
                raise FormulaError("未闭合的注释 { ... }", line=sl, col=sc)
            continue
        # // line comment
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                advance()
            continue
        sl, sc = mark()
        # two-char operators
        if i + 1 < n:
            pair = src[i : i + 2]
            if pair == ":=":
                tokens.append(Token("ASSIGN", ":=", sl, sc))
                advance(2)
                continue
            if pair in ("<=", ">=", "<>", "!=", "==", "&&", "||"):
                typ = {
                    "<=": "LE",
                    ">=": "GE",
                    "<>": "NE",
                    "!=": "NE",
                    "==": "EQ",
                    "&&": "AND",
                    "||": "OR",
                }[pair]
                tokens.append(Token(typ, pair, sl, sc))
                advance(2)
                continue
        if ch == ":":
            tokens.append(Token("ASSIGN", ":", sl, sc))
            advance()
            continue
        if ch == ";":
            tokens.append(Token("SEMI", ch, sl, sc))
            advance()
            continue
        if ch == ",":
            tokens.append(Token("COMMA", ch, sl, sc))
            advance()
            continue
        if ch == "(":
            tokens.append(Token("LPAREN", ch, sl, sc))
            advance()
            continue
        if ch == ")":
            tokens.append(Token("RPAREN", ch, sl, sc))
            advance()
            continue
        if ch == "+":
            tokens.append(Token("PLUS", ch, sl, sc))
            advance()
            continue
        if ch == "-":
            tokens.append(Token("MINUS", ch, sl, sc))
            advance()
            continue
        if ch == "*":
            tokens.append(Token("STAR", ch, sl, sc))
            advance()
            continue
        if ch == "/":
            tokens.append(Token("SLASH", ch, sl, sc))
            advance()
            continue
        if ch == "<":
            tokens.append(Token("LT", ch, sl, sc))
            advance()
            continue
        if ch == ">":
            tokens.append(Token("GT", ch, sl, sc))
            advance()
            continue
        if ch == "=":
            tokens.append(Token("EQ", ch, sl, sc))
            advance()
            continue
        if ch in ("'", '"'):
            quote = ch
            advance()
            start = i
            while i < n and src[i] != quote:
                if src[i] == "\n":
                    raise FormulaError("字符串跨行未闭合", line=sl, col=sc)
                advance()
            if i >= n:
                raise FormulaError("未闭合的字符串", line=sl, col=sc)
            tokens.append(Token("STRING", src[start:i], sl, sc))
            advance()  # closing quote
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and src[i + 1].isdigit()):
            start = i
            has_dot = ch == "."
            advance()
            while i < n and (src[i].isdigit() or (src[i] == "." and not has_dot)):
                if src[i] == ".":
                    has_dot = True
                advance()
            # scientific notation
            if i < n and src[i] in "eE":
                j = i + 1
                if j < n and src[j] in "+-":
                    j += 1
                if j < n and src[j].isdigit():
                    advance()  # e
                    if i < n and src[i] in "+-":
                        advance()
                    while i < n and src[i].isdigit():
                        advance()
            tokens.append(Token("NUMBER", src[start:i], sl, sc))
            continue
        if _is_ident_start(ch):
            start = i
            advance()
            while i < n and _is_ident_cont(src[i]):
                advance()
            raw = src[start:i]
            key = raw.upper() if raw.isascii() else raw
            if raw.isascii() and key in KEYWORDS:
                tokens.append(Token(key, raw, sl, sc))
            else:
                tokens.append(Token("IDENT", raw, sl, sc))
            continue
        raise FormulaError(f"无法识别的字符：{ch!r}", line=sl, col=sc)

    tokens.append(Token("EOF", "", line, col))
    return tokens
