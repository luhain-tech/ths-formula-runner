"""AST nodes for the Mai-language subset."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Node:
    line: int
    col: int


@dataclass
class Number(Node):
    value: float


@dataclass
class String(Node):
    value: str


@dataclass
class Ident(Node):
    name: str


@dataclass
class Call(Node):
    name: str
    args: list = field(default_factory=list)


@dataclass
class BinOp(Node):
    op: str
    left: Node = None  # type: ignore[assignment]
    right: Node = None  # type: ignore[assignment]


@dataclass
class UnaryOp(Node):
    op: str
    expr: Node = None  # type: ignore[assignment]


@dataclass
class Assign:
    name: str
    expr: Node
    line: int
    col: int


@dataclass
class Program:
    statements: list  # Assign | Node
    source: str = ""
