"""Recursive-descent parser for the Mai-language subset."""
from __future__ import annotations

from .ast_nodes import Assign, BinOp, Call, Ident, Node, Number, Program, String, UnaryOp
from .errors import FormulaError
from .lexer import Token, tokenize

CMP_TYPES = {"LT": "<", "GT": ">", "LE": "<=", "GE": ">=", "EQ": "=", "NE": "<>"}


class Parser:
    def __init__(self, tokens: list[Token], source: str = "") -> None:
        self.tokens = tokens
        self.source = source
        self.i = 0

    def peek(self) -> Token:
        return self.tokens[self.i]

    def typ(self) -> str:
        return self.peek().typ

    def advance(self) -> Token:
        tok = self.peek()
        if tok.typ != "EOF":
            self.i += 1
        return tok

    def expect(self, typ: str, what: str | None = None) -> Token:
        tok = self.peek()
        if tok.typ != typ:
            raise FormulaError(
                f"期望 {what or typ}，实际遇到 {tok.typ}"
                + (f" ({tok.value})" if tok.value else ""),
                line=tok.line,
                col=tok.col,
            )
        return self.advance()

    def parse(self) -> Program:
        stmts: list = []
        while self.typ() != "EOF":
            if self.typ() == "SEMI":
                self.advance()
                continue
            stmts.append(self.statement())
            if self.typ() == "SEMI":
                self.advance()
        if not stmts:
            raise FormulaError("公式为空，没有可执行的语句")
        return Program(statements=stmts, source=self.source)

    def statement(self) -> Assign | Node:
        # Assignment: IDENT := expr  or  IDENT : expr
        if self.typ() == "IDENT":
            nxt = self.tokens[self.i + 1] if self.i + 1 < len(self.tokens) else None
            if nxt is not None and nxt.typ == "ASSIGN":
                name_tok = self.advance()
                self.advance()  # := or :
                expr = self.or_expr()
                return Assign(name=name_tok.value, expr=expr, line=name_tok.line, col=name_tok.col)
        return self.or_expr()

    def or_expr(self) -> Node:
        left = self.and_expr()
        while self.typ() == "OR":
            tok = self.advance()
            right = self.and_expr()
            left = BinOp(line=tok.line, col=tok.col, op="OR", left=left, right=right)
        return left

    def and_expr(self) -> Node:
        left = self.not_expr()
        while self.typ() == "AND":
            tok = self.advance()
            right = self.not_expr()
            left = BinOp(line=tok.line, col=tok.col, op="AND", left=left, right=right)
        return left

    def not_expr(self) -> Node:
        if self.typ() == "NOT":
            tok = self.advance()
            # NOT(x) and NOT x are both unary NOT
            expr = self.not_expr()
            return UnaryOp(line=tok.line, col=tok.col, op="NOT", expr=expr)
        return self.comparison()

    def comparison(self) -> Node:
        left = self.add()
        while self.typ() in CMP_TYPES:
            tok = self.advance()
            right = self.add()
            left = BinOp(line=tok.line, col=tok.col, op=CMP_TYPES[tok.typ], left=left, right=right)
        return left

    def add(self) -> Node:
        left = self.mul()
        while self.typ() in ("PLUS", "MINUS"):
            tok = self.advance()
            right = self.mul()
            left = BinOp(
                line=tok.line,
                col=tok.col,
                op="+" if tok.typ == "PLUS" else "-",
                left=left,
                right=right,
            )
        return left

    def mul(self) -> Node:
        left = self.unary()
        while self.typ() in ("STAR", "SLASH"):
            tok = self.advance()
            right = self.unary()
            left = BinOp(
                line=tok.line,
                col=tok.col,
                op="*" if tok.typ == "STAR" else "/",
                left=left,
                right=right,
            )
        return left

    def unary(self) -> Node:
        if self.typ() in ("PLUS", "MINUS"):
            tok = self.advance()
            expr = self.unary()
            return UnaryOp(line=tok.line, col=tok.col, op="+" if tok.typ == "PLUS" else "-", expr=expr)
        return self.primary()

    def primary(self) -> Node:
        tok = self.peek()
        if tok.typ == "NUMBER":
            self.advance()
            try:
                val = float(tok.value)
            except ValueError as e:
                raise FormulaError(f"无法解析数字：{tok.value}", line=tok.line, col=tok.col) from e
            return Number(line=tok.line, col=tok.col, value=val)
        if tok.typ == "STRING":
            self.advance()
            return String(line=tok.line, col=tok.col, value=tok.value)
        if tok.typ == "IDENT":
            self.advance()
            if self.typ() == "LPAREN":
                self.advance()
                args = self.arg_list()
                self.expect("RPAREN", ")")
                return Call(line=tok.line, col=tok.col, name=tok.value, args=args)
            return Ident(line=tok.line, col=tok.col, name=tok.value)
        if tok.typ == "LPAREN":
            self.advance()
            expr = self.or_expr()
            self.expect("RPAREN", ")")
            return expr
        raise FormulaError(
            f"意外的符号：{tok.typ}" + (f" ({tok.value})" if tok.value else ""),
            line=tok.line,
            col=tok.col,
        )

    def arg_list(self) -> list[Node]:
        if self.typ() == "RPAREN":
            return []
        args = [self.or_expr()]
        while self.typ() == "COMMA":
            self.advance()
            args.append(self.or_expr())
        return args


def _walk_calls(node: Node):
    if isinstance(node, Call):
        yield node
        for arg in node.args:
            yield from _walk_calls(arg)
    elif isinstance(node, BinOp):
        yield from _walk_calls(node.left)
        yield from _walk_calls(node.right)
    elif isinstance(node, UnaryOp):
        yield from _walk_calls(node.expr)
    elif isinstance(node, Assign):
        yield from _walk_calls(node.expr)


def check_supported_functions(program: Program) -> None:
    """Raise FormulaError if the program calls a function that is not implemented."""
    from .functions import FUNCTIONS, normalize_name

    for stmt in program.statements:
        for node in _walk_calls(stmt):
            key = normalize_name(node.name)
            if key not in FUNCTIONS:
                raise FormulaError(
                    f"不支持的函数 {node.name}()",
                    line=node.line,
                    col=node.col,
                    func=node.name,
                )


def parse_formula(text: str) -> Program:
    tokens = tokenize(text)
    program = Parser(tokens, source=text).parse()
    check_supported_functions(program)
    return program
