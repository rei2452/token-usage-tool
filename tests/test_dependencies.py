"""部品どうしの参照が、決めた向きだけになっているかを確かめる。"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

import support

PACKAGE = support.ROOT / "src" / "tokenusage"
# 部品ごとに、参照してよい部品。ここにない部品を足したら、置き場所を決めてから追記する
ALLOWED: dict[str, set[str]] = {
    "__init__": set(),
    "records": set(),
    "pricing": {"records"},
    "readers": {"readers", "records"},
    "store": {"records"},
    "collect": {"readers", "records", "store"},
    "report": {"pricing", "records", "store"},
    "server": {"collect", "pricing", "readers", "report", "store"},
    "__main__": {"readers", "server", "store"},
}


def layer(path: Path) -> str:
    return path.relative_to(PACKAGE).parts[0].removesuffix(".py")


def imported_layers(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise AssertionError(f"相対参照は使わない: {path.name}")
            base = node.module or ""
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return {name.split(".")[1] for name in names if name.startswith("tokenusage.")}


class DependencyRuleTest(unittest.TestCase):
    def test_each_part_uses_only_allowed_parts(self) -> None:
        files = list(PACKAGE.rglob("*.py"))
        self.assertGreater(len(files), 5)
        for path in files:
            with self.subTest(path.name):
                self.assertIn(layer(path), ALLOWED)
                self.assertLessEqual(imported_layers(path), ALLOWED[layer(path)])
