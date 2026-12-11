"""Opening a scoreboard rebuilds a prior-turn fleet ledger that is not final.

On the production DAG (``production_dag_harness``), with no fleet table open. The
harness scoreboard is quiet, so its solves admit no solution and no
held-solution wake rebuilds a ledger the warm left alone.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.military_score_inference.inference_table_stream_registry import (
    controller_for_scope,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.errors import ComputeScopeAbortedError

from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
    wait_until_scheduled_rows_are_read,
)
from tests.production_dag_streams import (
    OpenStream,
    SettledRow,
    is_compute_idle,
    open_stream,
    record_held_wakes,
    run_until,
    settle,
)
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

PRIOR_TURN = STREAM_TURN - 1
RECOMPUTED_TURN = STREAM_TURN - 2

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    for built in build_production_dag(sample_turn, monkeypatch):
        held = record_held_wakes(built, monkeypatch)
        yield built
        assert held == []


def _leave_once_settled(dag: ProductionDag, stream: OpenStream) -> SettledRow:
    """Run the warm, and any re-admit it posts to the lane, to the end; then end the stream."""
    run_until(
        dag,
        lambda: (
            is_compute_idle(dag)
            and stream.has_terminal_after(0)
            and dag.orchestrator.drain_background_lane(timeout=WAIT_SECONDS)
            and is_compute_idle(dag)
        ),
    )
    controller = controller_for_scope(stream.scope)
    assert controller is not None
    wait_until_scheduled_rows_are_read(controller)
    stream.end(dag)
    return stream.settled_row()


def _visit_scoreboard(dag: ProductionDag, turn: int) -> SettledRow:
    return _leave_once_settled(dag, open_stream(dag, SCORES_ANALYTIC_ID, turn=turn))


def _steps_of_a_visit(dag: ProductionDag, turn: int) -> list[tuple[str, int]]:
    """The analytic and turn of each pool step a scoreboard visit runs."""
    start = len(dag.executed_steps)
    _visit_scoreboard(dag, turn)
    return [(scope.analytic_id, scope.turn) for scope, _step_kind in dag.executed_steps[start:]]


def _has_stored_row(dag: ProductionDag, turn: int) -> bool:
    return dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, turn, dag.player_id) is not None


def _has_final_ledger(dag: ProductionDag, turn: int) -> bool:
    return dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, turn, dag.player_id)


def test_scoreboards_opened_out_of_order_after_a_recompute_end_without_gaps(dag):
    assert _visit_scoreboard(dag, STREAM_TURN).evidence_gaps == []
    dag.set_backfill_earlier_turns(False)
    recomputed = open_stream(dag, SCORES_ANALYTIC_ID, turn=RECOMPUTED_TURN)
    settle(dag, recomputed)
    start = len(recomputed.events)
    dag.game.stack.analytics.recompute_scores_inference(GAME_ID, PERSPECTIVE, RECOMPUTED_TURN)
    settle(dag, recomputed, start)
    _leave_once_settled(dag, recomputed)
    assert not _has_final_ledger(dag, RECOMPUTED_TURN)
    assert not _has_final_ledger(dag, PRIOR_TURN)

    gaps_by_visit = [
        _visit_scoreboard(dag, turn).evidence_gaps
        for turn in (STREAM_TURN, PRIOR_TURN, STREAM_TURN)
    ]

    assert gaps_by_visit[0] == ["prior_fleet_incomplete"]
    assert gaps_by_visit[-1] == []
    assert _has_final_ledger(dag, PRIOR_TURN)


def test_reopening_over_a_prior_ledger_that_cannot_be_final_solves_nothing(dag):
    dag.set_backfill_earlier_turns(False)
    _visit_scoreboard(dag, PRIOR_TURN)
    _visit_scoreboard(dag, STREAM_TURN)
    assert _has_stored_row(dag, PRIOR_TURN)

    assert _steps_of_a_visit(dag, STREAM_TURN) == [(FLEET_ANALYTIC_ID, PRIOR_TURN)]
    assert not _has_final_ledger(dag, PRIOR_TURN)


def test_an_aborted_warm_costs_one_prior_turn_solve_on_the_next_open_only(dag):
    dag.set_backfill_earlier_turns(False)
    warm_scope = dag.scope(FLEET_ANALYTIC_ID, PRIOR_TURN)
    first = open_stream(dag, SCORES_ANALYTIC_ID)
    run_until(
        dag,
        lambda: first.has_terminal_after(0),
        hold=lambda scope, _step_kind: scope == warm_scope,
    )
    # The scoreboard's own persist bumps the player's evidence, which aborts the warm.
    aborted_warm = dag.orchestrator.nodes[warm_scope]
    assert aborted_warm.state == "failed"
    assert isinstance(aborted_warm.error, ComputeScopeAbortedError)
    _leave_once_settled(dag, first)
    assert not _has_stored_row(dag, PRIOR_TURN)

    second_open = _steps_of_a_visit(dag, STREAM_TURN)
    third_open = _steps_of_a_visit(dag, STREAM_TURN)

    assert second_open == [(FLEET_ANALYTIC_ID, PRIOR_TURN), (SCORES_ANALYTIC_ID, PRIOR_TURN)]
    assert third_open == [(FLEET_ANALYTIC_ID, PRIOR_TURN)]
    assert not _has_final_ledger(dag, PRIOR_TURN)
