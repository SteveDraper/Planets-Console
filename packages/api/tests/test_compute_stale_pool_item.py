"""A pool item is bound to the execution of its scope that dispatched it.

A node aborted and then replaced by a ``force_fresh`` submit runs as a newer
execution of the same scope. The older execution's item must not complete the
newer node, whether it was replaced while the item waited, when its step never
runs, or while its step ran, when the late finish is ignored.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.compute_lifecycle_records import kinds_and_reasons
from tests.stale_pool_item_helpers import StaleItemHarness


@pytest.fixture
def harness(sample_turn) -> Iterator[StaleItemHarness]:
    harness = StaleItemHarness(sample_turn)
    yield harness
    harness.pool.shutdown()


def test_an_item_replaced_while_it_waits_neither_runs_nor_completes_the_newer_execution(harness):
    harness.submit()
    fresh_generation = harness.abort_and_replace()

    harness.run_next_item()

    assert harness.thread_runs == []
    assert harness.node_outcome() == ("running", None)
    assert kinds_and_reasons(harness.ignored) == [("pool_item_dropped", "stale_execution")]
    assert len(harness.finished_items) == 1

    harness.run_next_item()

    assert harness.thread_runs == [fresh_generation]
    assert harness.node_outcome() == ("complete", {"generation": fresh_generation})
    assert len(harness.finished_items) == 2


def test_a_step_replaced_while_it_runs_does_not_complete_the_newer_execution(harness):
    stale_generation = harness.submit()

    harness.run_next_item(during_run=harness.abort_and_replace)

    assert harness.thread_runs == [stale_generation]
    assert harness.node_outcome() == ("running", None)
    assert kinds_and_reasons(harness.ignored) == [("pool_finish_ignored", "stale_execution")]
    assert len(harness.finished_items) == 1

    harness.run_next_item()

    fresh_generation = harness.orchestrator.nodes[harness.scope].execution_generation
    assert fresh_generation != stale_generation
    assert harness.thread_runs == [stale_generation, fresh_generation]
    assert harness.node_outcome() == ("complete", {"generation": fresh_generation})
    assert len(harness.finished_items) == 2
