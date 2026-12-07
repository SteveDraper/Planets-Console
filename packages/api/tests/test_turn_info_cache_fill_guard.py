"""Only the stored-turn reader fills the TurnInfo cache.

``StoredTurnInfoReader`` holds the only handle to the cache and fills it with its
own decode, so a turn held anywhere else is never installed after a write drops it.
The scan is of attribute calls in the AST.
"""

from __future__ import annotations

import ast
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1] / "api"
FILLER = API_ROOT / "services" / "stored_turn_info_reader.py"


def _get_or_fill_calls(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        f"{path.relative_to(API_ROOT)}:{node.lineno} calls .get_or_fill"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get_or_fill"
    ]


def test_only_the_stored_turn_reader_calls_get_or_fill():
    violations = [
        violation
        for path in sorted(API_ROOT.rglob("*.py"))
        if path != FILLER
        for violation in _get_or_fill_calls(path)
    ]

    assert violations == []


def test_the_scan_sees_the_reader_fill():
    assert _get_or_fill_calls(FILLER)
