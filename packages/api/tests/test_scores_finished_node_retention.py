"""A finished scores node holds no row result, action catalog or export snapshot.

The row's outcome listeners get the whole result once, which is how the action
catalog reaches the Diagnostics scores tab. After that only storage has the row.
"""

from __future__ import annotations

import gc
import weakref

import pytest
from api.analytics.military_score_inference.inference_row_runner import TierJobRowComplete
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.row_complete_factory import row_complete_with_summary
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.scores import exports as scores_exports
from api.analytics.scores.compute_orchestration import settled_scores_result_wire
from api.transport.inference_stream_wire import row_complete_to_complete_wire_event

from tests.scores_exports_helpers import (
    inference_target_player_id,
    materialize_scores_tree,
    scores_query_context,
)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

ACTION_CATALOG = {"catalogSize": 1, "shipBuildCombos": [{"comboId": "x"}]}


def _row_complete_with_catalog() -> TierJobRowComplete:
    return TierJobRowComplete(
        row_complete=row_complete_with_summary(
            InferenceResult(
                status=STATUS_EXACT,
                solutions=(),
                diagnostics={"turn": 1, "actionCatalog": ACTION_CATALOG},
            ),
            summary="finished",
        ),
    )


def test_a_finished_node_keeps_only_its_run_id(ladder):
    outcome = _row_complete_with_catalog()
    row_result = weakref.ref(outcome.row_complete)
    ladder.submit()
    run_id = ladder.session.run_id
    ladder.run_tier(outcome)
    del outcome
    gc.collect()

    node = ladder.orchestrator.nodes[ladder.scope]
    assert node.state == "complete"
    assert node.result_wire == {"runId": run_id}
    assert ladder.persisted_summary() == "finished"
    assert row_result() is None


def test_the_row_complete_event_carries_the_catalog_the_node_and_storage_drop(ladder):
    catalogs_sent: list[object] = []

    def record_event(snapshot) -> None:
        event = row_complete_to_complete_wire_event(snapshot.result_wire["rowComplete"])
        catalogs_sent.append(event["diagnostics"]["actionCatalog"])

    ladder.orchestrator.observers.register_scope_outcome_listener(record_event)
    ladder.submit()
    ladder.run_tier(_row_complete_with_catalog())

    assert catalogs_sent == [ACTION_CATALOG]
    scope = ladder.scope
    stored_row = ladder.persistence.get_row(
        scope.game_id, scope.perspective, scope.turn, scope.player_id
    )
    assert stored_row is not None
    assert stored_row.diagnostics is None


def test_a_finished_node_is_reused_without_a_new_solve(ladder):
    ladder.submit()
    ladder.run_tier(_row_complete_with_catalog())
    finished = ladder.orchestrator.nodes[ladder.scope]
    steps_run = len(ladder.submitted_work)

    handle = ladder.resubmit_finished()

    assert ladder.orchestrator.nodes[ladder.scope] is finished
    assert handle.state == "complete"
    assert handle.error is None
    assert len(ladder.submitted_work) == steps_run


def test_a_wire_without_a_run_settles_to_an_empty_one():
    assert settled_scores_result_wire({"exportTree": {"solutions": []}}) == {}
    assert settled_scores_result_wire({}) == {}


def test_a_query_context_keeps_no_snapshot_of_an_export_it_built(sample_turn, monkeypatch):
    snapshots: list[weakref.ref] = []
    real_resolve = scores_exports.resolve_scores_export

    def resolve_and_record(*args, **kwargs):
        resolved = real_resolve(*args, **kwargs)
        snapshots.append(weakref.ref(resolved.snapshot))
        return resolved

    monkeypatch.setattr(scores_exports, "resolve_scores_export", resolve_and_record)
    ctx = scores_query_context(sample_turn)

    materialize_scores_tree(ctx, inference_target_player_id(sample_turn))
    gc.collect()

    assert snapshots
    assert all(snapshot() is None for snapshot in snapshots)
