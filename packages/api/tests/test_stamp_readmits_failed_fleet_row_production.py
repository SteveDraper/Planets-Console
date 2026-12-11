"""A failed open fleet row recovers when a stamped scoreboard persist supplies its scores.

On the production DAG (``production_dag_harness``). The harness scoreboard is
quiet, so its solves admit no solution and no held-solution wake re-admits the
row in place of the stamp.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.scores.compute_orchestration import ScoresPersistencePolicy
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID

from tests.production_dag_harness import STREAM_TURN, ProductionDag, build_production_dag
from tests.production_dag_streams import open_stream, record_held_wakes, settle
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

pytestmark = [
    pytest.mark.usefixtures("no_scores_row_runs"),
    pytest.mark.allows_contained_callback_errors,
]


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


def _fail_stream_turn_scores_persists(monkeypatch) -> list[bool]:
    """Make the stream turn's scores persist raise while the returned flag holds True."""
    is_unusable = [True]
    persist = ScoresPersistencePolicy.persist

    def persist_unless_unusable(policy, ctx, scope, wire):
        if is_unusable[0] and scope.turn == STREAM_TURN:
            raise RuntimeError("unusable scores input")
        return persist(policy, ctx, scope, wire)

    monkeypatch.setattr(ScoresPersistencePolicy, "persist", persist_unless_unusable)
    return is_unusable


def _evidence_generation(dag: ProductionDag) -> int:
    return dag.fleet.evidence_mark(GAME_ID, PERSPECTIVE, dag.player_id).evidence_generation


def test_a_stamped_scoreboard_persist_recovers_the_failed_fleet_row(dag, monkeypatch):
    held = record_held_wakes(dag, monkeypatch)
    is_unusable = _fail_stream_turn_scores_persists(monkeypatch)
    fleet = open_stream(dag, FLEET_ANALYTIC_ID)
    settle(dag, fleet)

    assert fleet.settled_row().terminal == {"type": "error", "isFinal": None}
    assert dag.orchestrator.nodes[dag.scope(FLEET_ANALYTIC_ID, STREAM_TURN)].state == "failed"
    generation = _evidence_generation(dag)
    start = len(fleet.events)

    is_unusable[0] = False
    scores = open_stream(dag, SCORES_ANALYTIC_ID)
    settle(dag, scores)
    settle(dag, fleet, start)

    assert _evidence_generation(dag) == generation
    assert fleet.settled_row(start).terminal == {"type": "complete", "isFinal": True}
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    assert held == []
    fleet.end(dag)
    scores.end(dag)
