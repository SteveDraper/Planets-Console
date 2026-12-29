"""Guardrails against reintroducing thrash-era cancel/persist dual paths."""

from __future__ import annotations

import re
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
    "_mark_row_run_cancelled",
    "_mark_stamped_row_run_cancelled",
    "_retire_row_run",
)

_LIFECYCLE_MUTATOR_FILES = frozenset(
    {
        "analytics/scores/row_lifecycle.py",
        "analytics/scores/tier_row_run_registry.py",
    }
)
_DRAIN_HELPER_FILES = frozenset(
    {
        "streaming/table_stream/stream_drain.py",
        "streaming/table_stream/row_stream_resolution_registry.py",
    }
)

# Each registry-private helper, with the only production files that may name it:
# the registry that defines it and the facade that adapters call instead.
_PRIVATE_HELPER_FILES = {
    "_detach_row_run": _LIFECYCLE_MUTATOR_FILES,
    "_drop_row_run": _LIFECYCLE_MUTATOR_FILES,
    "_drop_stamped_row_run": _LIFECYCLE_MUTATOR_FILES,
    "_mark_multiplex_closed": _DRAIN_HELPER_FILES,
    "_seal_canceled_finish": _DRAIN_HELPER_FILES,
    "_is_multiplex_closed": _DRAIN_HELPER_FILES,
    "_clear_multiplex_closed_if_soft": _DRAIN_HELPER_FILES,
}


def _iter_production_py_files() -> list[Path]:
    return sorted(p for p in _API_ROOT.rglob("*.py") if "__pycache__" not in p.parts)


def _rel(path: Path) -> str:
    return path.relative_to(_API_ROOT).as_posix()


def _production_files_naming(name: str) -> set[str]:
    """Production files that contain ``name`` as a whole word, comments included.

    An underscore-prefixed name is a different word, so ``_seal`` does not count as ``seal``.
    """
    whole_word = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}\b")
    return {
        _rel(path)
        for path in _iter_production_py_files()
        if whole_word.search(path.read_text(encoding="utf-8"))
    }


@pytest.mark.parametrize("name", _RETIRED_BARE_NAMES)
def test_retired_thrash_names_absent_from_production(name: str) -> None:
    offenders = sorted(_production_files_naming(name))
    assert not offenders, f"{name!r} found in production: {offenders}"


@pytest.mark.parametrize("name", _PRIVATE_HELPER_FILES)
def test_private_helpers_named_only_by_their_registry_and_facade(name: str) -> None:
    """Adapters must not reach a private helper by import, attribute or re-export.

    The match is exact, so a renamed helper fails here instead of leaving its guard idle.
    """
    assert _production_files_naming(name) == _PRIVATE_HELPER_FILES[name]
