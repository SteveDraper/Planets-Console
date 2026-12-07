"""Only the scoreboard delta module, models and serialization read the six change columns.

Every other reader goes through ``scoreboard_row_changes``, which returns None for a row
whose changes are not known, so an unknown row is never read as zero. The scan is of
attribute reads in the AST, so ``getattr`` and ``asdict`` reads are out of its reach.
"""

from __future__ import annotations

import ast
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1] / "api"
CHANGE_COLUMNS = frozenset(
    {
        "shipchange",
        "freighterchange",
        "planetchange",
        "starbasechange",
        "militarychange",
        "prioritypointchange",
    }
)
ALLOWED_PATHS = (
    API_ROOT / "concepts" / "scoreboard_deltas.py",
    API_ROOT / "models",
    API_ROOT / "serialization",
)


def _is_allowed(path: Path) -> bool:
    return any(path == allowed or allowed in path.parents for allowed in ALLOWED_PATHS)


def _change_column_reads(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        f"{path.relative_to(API_ROOT)}:{node.lineno} reads .{node.attr}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in CHANGE_COLUMNS
    ]


def test_only_the_allowed_modules_read_scoreboard_change_columns():
    violations = [
        violation
        for path in sorted(API_ROOT.rglob("*.py"))
        if not _is_allowed(path)
        for violation in _change_column_reads(path)
    ]

    assert violations == []


def test_the_scan_sees_the_reads_in_the_delta_module():
    assert _change_column_reads(API_ROOT / "concepts" / "scoreboard_deltas.py")
