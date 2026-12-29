"""Guardrails against reintroducing thrash-era cancel/persist dual paths."""

from __future__ import annotations

import ast
import re
from importlib.util import resolve_name
from pathlib import Path

import pytest

_API_ROOT = Path(__file__).resolve().parents[1] / "api"

# Names retired by ADR 0006 / DAG_optimization thrash freeze. Must not reappear
# as bare identifiers in production packages/api/api.
_RETIRED_BARE_NAMES = (
    "unregister_row_run",
    "CancelFence",
    "cancel_fence_store",
    "known_run_allow",
    "DENY_CANCEL",
    "REFUSE_UNKNOWN",
    "SoftStreamAction",
    "mark_multiplex_closed",  # use stream_drain / _mark_multiplex_closed only
    "seal_canceled_finish",  # use stream_drain / _seal_canceled_finish only
    "RowRunPhase.CANCELLED",
    "snapshot_persist_decision",
    "PersistDecision",
    "persist_decision",
    "persist_decision_from_admission",
    "decide_scores_row_persist",
    "PersistAdmission",
    "CANCEL_DENY",
    "get_persist_admission",
    "_cancelled_admissions",
    "_cancelled_run_by_scope",
    "row_run_admission",
)

_LIFECYCLE_MUTATOR_MODULE = "api.analytics.scores.tier_row_run_registry"
_LIFECYCLE_MUTATORS = frozenset({"_detach_row_run", "_drop_row_run", "_drop_stamped_row_run"})
_LIFECYCLE_MUTATOR_ALLOW = frozenset(
    {
        "analytics/scores/row_lifecycle.py",
        "analytics/scores/tier_row_run_registry.py",
    }
)
_DRAIN_HELPER_MODULE = "api.streaming.table_stream.row_stream_resolution_registry"
_DRAIN_HELPERS = frozenset(
    {
        "_mark_multiplex_closed",
        "_seal_canceled_finish",
        "_is_multiplex_closed",
        "_clear_multiplex_closed_if_soft",
    }
)
_DRAIN_HELPER_ALLOW = frozenset(
    {
        "streaming/table_stream/stream_drain.py",
        "streaming/table_stream/row_stream_resolution_registry.py",
    }
)


def _iter_production_py_files() -> list[Path]:
    return sorted(p for p in _API_ROOT.rglob("*.py") if "__pycache__" not in p.parts)


def _rel(path: Path) -> str:
    return path.relative_to(_API_ROOT).as_posix()


def _names_imported_from(module: str, source: str, *, importer_package: str) -> set[str]:
    """Names that ``source`` takes from ``module`` with a from-import, in any layout.

    ``importer_package`` is the package holding the source; relative imports resolve
    against it.
    """
    return {
        alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
        and resolve_name("." * node.level + (node.module or ""), importer_package) == module
        for alias in node.names
    }


def _production_importers(module: str, names: frozenset[str]) -> set[str]:
    """Production files that from-import any of ``names`` from ``module``."""
    return {
        _rel(path)
        for path in _iter_production_py_files()
        if names
        & _names_imported_from(
            module,
            path.read_text(encoding="utf-8"),
            importer_package=".".join(path.relative_to(_API_ROOT.parent).parent.parts),
        )
    }


@pytest.mark.parametrize("name", _RETIRED_BARE_NAMES)
def test_retired_thrash_names_absent_from_production(name: str) -> None:
    # Reject bare name but allow underscore-prefixed private helpers.
    compiled = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}\b")
    offenders = [
        _rel(path)
        for path in _iter_production_py_files()
        if compiled.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"{name!r} found in production: {offenders}"


def test_lifecycle_mutators_only_imported_by_row_lifecycle() -> None:
    """Adapters must not call registry-private shell mutators directly."""
    importers = _production_importers(_LIFECYCLE_MUTATOR_MODULE, _LIFECYCLE_MUTATORS)
    offenders = sorted(importers - _LIFECYCLE_MUTATOR_ALLOW)
    assert not offenders, f"lifecycle mutators imported outside allowlist: {offenders}"


def test_drain_helpers_only_imported_by_stream_drain() -> None:
    """Adapters must not call registry-private drain helpers directly."""
    importers = _production_importers(_DRAIN_HELPER_MODULE, _DRAIN_HELPERS)
    offenders = sorted(importers - _DRAIN_HELPER_ALLOW)
    assert not offenders, f"drain helpers imported outside allowlist: {offenders}"


def test_the_scan_sees_the_allowed_importers() -> None:
    assert "analytics/scores/row_lifecycle.py" in _production_importers(
        _LIFECYCLE_MUTATOR_MODULE, _LIFECYCLE_MUTATORS
    )
    assert "streaming/table_stream/stream_drain.py" in _production_importers(
        _DRAIN_HELPER_MODULE, _DRAIN_HELPERS
    )


@pytest.mark.parametrize(
    "source",
    [
        "from api.streaming.registry import public_name, _private_name",
        "from api.streaming.registry import (\n    public_name,\n    _private_name,\n)",
        "from api.streaming.registry import public_name, \\\n    _private_name",
        "from api.streaming.registry import _private_name as renamed",
        "def lazy():\n    from api.streaming.registry import _private_name",
        "from ..streaming.registry import _private_name",
    ],
    ids=["single-line", "parenthesised", "backslash", "aliased", "in-function", "relative"],
)
def test_the_scan_sees_every_from_import_form(source: str) -> None:
    assert "_private_name" in _names_imported_from(
        "api.streaming.registry", source, importer_package="api.analytics"
    )


def test_the_scan_ignores_the_same_name_from_another_module() -> None:
    assert not _names_imported_from(
        "api.streaming.registry",
        "from api.streaming.other import _private_name",
        importer_package="api.analytics",
    )
