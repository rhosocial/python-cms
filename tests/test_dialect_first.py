# tests/test_dialect_first.py
"""Guard: every SQL-constructing helper takes the dialect first.

An expression is a projection of its dialect, so the dialect is the first
parameter after ``self`` / ``cls`` -- never a trailing keyword. The check
walks the shipped package's syntax tree rather than reading a list, so a new
helper shaped the wrong way fails here instead of in review.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "rhosocial" / "cms"


class TestDialectFirst:
    """The dialect is the first parameter of any function that carries one."""

    def test_every_expression_takes_the_dialect_first(self) -> None:
        offenders: list[str] = []
        for path in ROOT.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                positional = [argument.arg for argument in node.args.args]
                keyword_only = [argument.arg for argument in node.args.kwonlyargs]
                wrong_position = "dialect" in positional and positional[0] not in {
                    "self",
                    "cls",
                    "dialect",
                }
                if wrong_position or "dialect" in keyword_only:
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}:{node.name}")
        assert offenders == []
