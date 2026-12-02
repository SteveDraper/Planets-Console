"""The callback a persist returns runs once the write has landed, whatever happens to the node."""

from __future__ import annotations

import pytest

from tests.compute_orchestrator_fixtures import persist_once_then_abandon

STATE_AFTER_ABANDON = {"stale_epoch": "running", "cancel": "failed", None: "complete"}


@pytest.mark.parametrize("abandon", tuple(STATE_AFTER_ABANDON))
def test_a_returned_persist_callback_runs_whether_or_not_the_node_completes(sample_turn, abandon):
    """A stale epoch re-queues the node and a cancel fails it; the callback runs once either way."""
    callback_runs: list[None] = []

    handle = persist_once_then_abandon(
        sample_turn, lambda: lambda: callback_runs.append(None), abandon
    )

    assert handle.state == STATE_AFTER_ABANDON[abandon]
    assert len(callback_runs) == 1


@pytest.mark.parametrize("abandon", tuple(STATE_AFTER_ABANDON))
def test_a_persist_that_returns_no_callback_schedules_nothing(sample_turn, abandon):
    """Scores and homeworld persists return None; an abandon after their write is unchanged."""
    handle = persist_once_then_abandon(sample_turn, lambda: None, abandon)

    assert handle.state == STATE_AFTER_ABANDON[abandon]
