"""条件表达式解析与求值。

语法（大小写不敏感）：
    expr   := or_expr
    or_expr:= and_expr ( 'or' and_expr )*
    and_expr := unary ( 'and' unary )*
    unary  := 'not' unary | '(' expr ')' | ITEM
    ITEM   := 项1 / 项2 / ...

- 优先级：not > and > or
- 短路：and 遇假即停、or 遇真即停
- 项名按名字查表，与顺序无关
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional


class ExprError(ValueError):
    """表达式语法错误或引用了不存在的项。"""


# ---------------- 词法 ----------------
_TOKEN_RE = re.compile(
    r"\s*(?:(?P<lparen>\()|(?P<rparen>\))|(?P<and>and\b)|(?P<or>or\b)|(?P<not>not\b)"
    r"|(?P<item>[^\s()]+))",
    re.IGNORECASE,
)


@dataclass
class Tok:
    kind: str     # lparen / rparen / and / or / not / item
    value: str


def tokenize(expr: str) -> list[Tok]:
    tokens: list[Tok] = []
    pos = 0
    text = expr.strip()
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m or m.end() == pos:
            raise ExprError(f"无法识别的位置：{text[pos:pos + 10]!r}")
        pos = m.end()
        if m.group("lparen"):
            tokens.append(Tok("lparen", "("))
        elif m.group("rparen"):
            tokens.append(Tok("rparen", ")"))
        elif m.group("and"):
            tokens.append(Tok("and", "and"))
        elif m.group("or"):
            tokens.append(Tok("or", "or"))
        elif m.group("not"):
            tokens.append(Tok("not", "not"))
        else:
            tokens.append(Tok("item", m.group("item")))
    return tokens


# ---------------- 语法树 ----------------
class Expr:
    def eval(self, lookup: Callable[[str], bool]) -> tuple[bool, str]:
        raise NotImplementedError


@dataclass
class ItemExpr(Expr):
    name: str

    def eval(self, lookup):
        ok = lookup(self.name)
        return ok, self.name


@dataclass
class NotExpr(Expr):
    child: Expr

    def eval(self, lookup):
        ok, detail = self.child.eval(lookup)
        return (not ok), f"not({detail})"


@dataclass
class AndExpr(Expr):
    left: Expr
    right: Expr

    def eval(self, lookup):
        ok_l, d_l = self.left.eval(lookup)
        if not ok_l:
            return False, d_l          # 短路
        ok_r, d_r = self.right.eval(lookup)
        return ok_r, f"{d_l} and {d_r}"


@dataclass
class OrExpr(Expr):
    left: Expr
    right: Expr

    def eval(self, lookup):
        ok_l, d_l = self.left.eval(lookup)
        if ok_l:
            return True, d_l           # 短路
        ok_r, d_r = self.right.eval(lookup)
        return ok_r, f"{d_l} or {d_r}"


# ---------------- 递归下降解析 ----------------
class _Parser:
    def __init__(self, tokens: list[Tok]) -> None:
        self.t = tokens
        self.i = 0

    def peek(self) -> Optional[Tok]:
        return self.t[self.i] if self.i < len(self.t) else None

    def eat(self, kind: str) -> Optional[Tok]:
        tok = self.peek()
        if tok and tok.kind == kind:
            self.i += 1
            return tok
        return None

    def parse(self) -> Expr:
        if not self.t:
            raise ExprError("表达式为空")
        node = self.parse_or()
        if self.i != len(self.t):
            tok = self.peek()
            raise ExprError(f"多余的内容：{tok.value if tok else '?'}")
        return node

    def parse_or(self) -> Expr:
        node = self.parse_and()
        while self.eat("or"):
            node = OrExpr(node, self.parse_and())
        return node

    def parse_and(self) -> Expr:
        node = self.parse_unary()
        while self.eat("and"):
            node = AndExpr(node, self.parse_unary())
        return node

    def parse_unary(self) -> Expr:
        if self.eat("not"):
            return NotExpr(self.parse_unary())
        if self.eat("lparen"):
            node = self.parse_or()
            if not self.eat("rparen"):
                raise ExprError("括号不匹配：缺少 )")
            return node
        tok = self.eat("item")
        if tok:
            return ItemExpr(tok.value)
        nxt = self.peek()
        raise ExprError(f"这里需要一个项，却遇到 {nxt.value if nxt else '结尾'}")


def parse(expr: str) -> Expr:
    """解析表达式。语法错误抛 ExprError。"""
    return _Parser(tokenize(expr)).parse()


def validate(expr: str, known_items: list[str]) -> Optional[str]:
    """校验表达式。返回 None 表示正常，否则返回错误说明。"""
    if not expr.strip():
        return None
    try:
        tree = parse(expr)
    except ExprError as e:
        return f"语法错误：{e}"
    used = collect_items(tree)
    unknown = [u for u in used if u not in known_items]
    if unknown:
        return f"引用了不存在的项：{', '.join(unknown)}"
    return None


def collect_items(tree: Expr) -> list[str]:
    out: list[str] = []

    def walk(n: Expr) -> None:
        if isinstance(n, ItemExpr):
            if n.name not in out:
                out.append(n.name)
        elif isinstance(n, NotExpr):
            walk(n.child)
        elif isinstance(n, (AndExpr, OrExpr)):
            walk(n.left)
            walk(n.right)

    walk(tree)
    return out
