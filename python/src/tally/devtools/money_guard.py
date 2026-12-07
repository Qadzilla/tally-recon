"""Static guard: fail if a float touches a money value.

Run as ``python -m tally.devtools.money_guard [paths...]`` (CI runs it on ``src/tally``).

Rules, applied to every Python file:

1. ``float(...)`` calls are errors.
2. A float literal assigned to, compared with, or passed as a keyword to a money-like
   name is an error.
3. A ``float`` annotation on a money-like name is an error.
4. True division ``/`` with a money-like operand is an error; use ``//`` or ``divmod``.

Money-like names contain one of: amount, cents, balance, total, burn, cash, price, cost,
spend, fee, minor, money. A line can opt out with ``# money-guard: ok - <reason>`` when
the value is provably not money (for example a confidence score); the reason is required.
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

MONEY_NAME = re.compile(
    r"(amount|cents|balance|total|burn|cash|price|cost|spend|fee|minor|money)", re.IGNORECASE
)
OPT_OUT = re.compile(r"#\s*money-guard:\s*ok\s*-\s*\S+")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


def _name_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return key.value
        return _name_of(node.value)
    return None


def _is_money(node: ast.AST) -> bool:
    name = _name_of(node)
    return bool(name and MONEY_NAME.search(name))


def _is_float_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.UnaryOp):
        return _is_float_literal(node.operand)
    return isinstance(node, ast.Constant) and isinstance(node.value, float)


def _is_float_annotation(node: ast.AST | None) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Name):
        return node.id == "float"
    if isinstance(node, ast.BinOp):
        return _is_float_annotation(node.left) or _is_float_annotation(node.right)
    if isinstance(node, ast.Subscript):
        return _is_float_annotation(node.slice)
    if isinstance(node, ast.Tuple):
        return any(_is_float_annotation(e) for e in node.elts)
    return False


class _Visitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.findings: list[Finding] = []

    def _add(self, node: ast.AST, message: str) -> None:
        self.findings.append(Finding(self.path, getattr(node, "lineno", 0), message))

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name) and node.func.id == "float":
            self._add(node, "float() call; money must stay integer minor units")
        for kw in node.keywords:
            if kw.arg and MONEY_NAME.search(kw.arg) and _is_float_literal(kw.value):
                self._add(kw.value, f"float literal passed as money keyword '{kw.arg}'")
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if _is_float_literal(node.value):
            for target in node.targets:
                if _is_money(target):
                    self._add(node, f"float literal assigned to money name '{_name_of(target)}'")
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if _is_money(node.target):
            if _is_float_annotation(node.annotation):
                self._add(node, f"money name '{_name_of(node.target)}' annotated as float")
            if node.value is not None and _is_float_literal(node.value):
                self._add(node, f"float literal assigned to money name '{_name_of(node.target)}'")
        self.generic_visit(node)

    def visit_arg(self, node: ast.arg) -> None:
        if MONEY_NAME.search(node.arg) and _is_float_annotation(node.annotation):
            self._add(node, f"money argument '{node.arg}' annotated as float")
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Div) and (_is_money(node.left) or _is_money(node.right)):
            self._add(node, "true division on a money value; use // or divmod")
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        operands = [node.left, *node.comparators]
        if any(_is_money(o) for o in operands) and any(_is_float_literal(o) for o in operands):
            self._add(node, "money value compared with a float literal")
        self.generic_visit(node)


def check_source(source: str, path: str = "<string>") -> list[Finding]:
    """Return guard findings for one Python source string."""
    tree = ast.parse(source, filename=path)
    visitor = _Visitor(path)
    visitor.visit(tree)
    lines = source.splitlines()
    return [
        f
        for f in visitor.findings
        if not (0 < f.line <= len(lines) and OPT_OUT.search(lines[f.line - 1]))
    ]


def check_paths(paths: list[Path]) -> list[Finding]:
    findings: list[Finding] = []
    for root in paths:
        files = [root] if root.is_file() else sorted(root.rglob("*.py"))
        for file in files:
            findings.extend(check_source(file.read_text(encoding="utf-8"), str(file)))
    return findings


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    roots = [Path(a) for a in args] or [Path(__file__).resolve().parents[1]]
    findings = check_paths(roots)
    for f in findings:
        print(f)  # noqa: T201 - this is a command-line tool
    if findings:
        print(f"money guard: {len(findings)} finding(s)")  # noqa: T201 - command-line output
        return 1
    print("money guard: no floats touch money values")  # noqa: T201 - command-line output
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
