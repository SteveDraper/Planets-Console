"""A Backfill-on re-admit settles each live row where a fresh connect with Backfill on would.

On the production DAG (``production_dag_harness``), a table stream opened with
Backfill earlier turns off settles first. The setting then turns on and the
game's live rows are re-admitted (``submit_on_walks_for_live_streams``). Once
that work settles, each row's terminal paint, evidence gaps, settled label and
stored result equal what a fresh connect with Backfill on shows next, and that
connect finds nothing left to compute.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from concurrent.futures import Future

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.military_score_inference.inference_table_stream_registry import (
    controller_for_scope as scores_controller_for_scope,
)
from api.analytics.on_walk_live import submit_on_walks_for_live_streams
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID

from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
)
from tests.production_dag_streams import (
    STREAM_KINDS,
    OpenStream,
    SettledRow,
    is_settled,
    open_stream,
    run_until,
    settle,
)
from tests.scores_row_lifecycle_test_helpers import _session_for_player
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


def _turn_backfill_on_and_settle(dag: ProductionDag, stream: OpenStream) -> int:
    """Turn Backfill on as its toggle does, then settle the re-admits; return the event mark."""
    start = len(stream.events)
    dag.set_backfill_earlier_turns(True)
    readmits: Iterable[Future[None]] = submit_on_walks_for_live_streams(
        GAME_ID, orchestrator=dag.orchestrator
    )
    run_until(
        dag,
        lambda: all(future.done() for future in readmits) and is_settled(dag, stream, start),
    )
    return start


def _stored_result(dag: ProductionDag, analytic_id: str) -> object:
    if analytic_id == SCORES_ANALYTIC_ID:
        return dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    return dag.fleet.peek_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)


def _fresh_connect_row(dag: ProductionDag, analytic_id: str) -> SettledRow:
    """The row a fresh connect with Backfill on shows once its own work settles."""
    fresh = open_stream(dag, analytic_id)
    settle(dag, fresh)
    row = fresh.settled_row()
    fresh.end(dag)
    return row


def _delete_stored_scores_row(dag: ProductionDag) -> None:
    dag.scores_rows.delete_row(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)


@pytest.mark.parametrize(
    ("analytic_id", "after_off_setting_settles"),
    [
        (SCORES_ANALYTIC_ID, lambda _dag: None),
        (SCORES_ANALYTIC_ID, _delete_stored_scores_row),
        (FLEET_ANALYTIC_ID, lambda _dag: None),
    ],
    ids=["scores prior fleet incomplete", "scores no stored row", "fleet prior fleet incomplete"],
)
def test_a_toggled_row_settles_as_a_fresh_connect_shows_it(
    dag, analytic_id, after_off_setting_settles
):
    dag.set_backfill_earlier_turns(False)
    stream = open_stream(dag, analytic_id)
    settle(dag, stream)
    assert stream.settled_row().evidence_gaps == ["prior_fleet_incomplete"]
    after_off_setting_settles(dag)

    start = _turn_backfill_on_and_settle(dag, stream)

    stored = _stored_result(dag, analytic_id)
    # Ending the stream joins its consumer, so it holds the re-admitted run's terminal.
    stream.end(dag)
    toggled = stream.settled_row(start)
    fresh = _fresh_connect_row(dag, analytic_id)
    assert toggled == fresh
    assert toggled.evidence_gaps == []
    assert toggled.label is None
    # The fresh connect served the stored result: the toggle left it no work.
    assert _stored_result(dag, analytic_id) == stored


def _uninstall_the_row_by_a_failed_reschedule(dag: ProductionDag, monkeypatch) -> None:
    """Fail one reschedule of the row, which closes it with an error and installs no run."""
    controller = scores_controller_for_scope(STREAM_KINDS[SCORES_ANALYTIC_ID].scope_at(STREAM_TURN))
    assert controller is not None
    schedule = controller.schedule_player_row

    def fail_once(player_id, admission):
        monkeypatch.setattr(controller, "schedule_player_row", schedule)
        raise RuntimeError("tier ladder failed")

    monkeypatch.setattr(controller, "schedule_player_row", fail_once)
    assert controller.reschedule_player(dag.player_id) is True
    assert dag.player_id not in controller.scheduled_rows


@pytest.mark.allows_contained_callback_errors
def test_a_foreign_run_is_replaced_and_its_waiting_fleet_dependent_completes(dag, monkeypatch):
    """A background run holds the row's scope with no row run installed.

    The re-admit cancels it, which aborts its scores node; the row's own run
    replaces the node, the row reads a terminal, and the fleet node that was
    waiting on the scores scope completes final.
    """
    stream = open_stream(dag, SCORES_ANALYTIC_ID)
    settle(dag, stream)
    _uninstall_the_row_by_a_failed_reschedule(dag, monkeypatch)
    _delete_stored_scores_row(dag)
    dag.fleet.delete_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    ensured: dict[str, list[str]] = {}

    def ensure_fleet() -> None:
        handles = dag.orchestrator.ensure_scopes(
            (dag.request(FLEET_ANALYTIC_ID, STREAM_TURN),), timeout=WAIT_SECONDS
        )
        ensured["states"] = [handle.state for handle in handles]

    ensurer = threading.Thread(target=ensure_fleet, name="ensure", daemon=True)
    ensurer.start()
    scores_scope = dag.scope(SCORES_ANALYTIC_ID, STREAM_TURN)
    fleet_scope = dag.scope(FLEET_ANALYTIC_ID, STREAM_TURN)
    run_until(
        dag,
        lambda: (
            (node := dag.orchestrator.nodes.get(fleet_scope)) is not None
            and node.state == "waiting_deps"
        ),
        hold=lambda scope, _step_kind: scope == scores_scope,
    )
    assert dag.orchestrator.nodes[scores_scope].state == "running"
    controller = scores_controller_for_scope(STREAM_KINDS[SCORES_ANALYTIC_ID].scope_at(STREAM_TURN))
    assert controller is not None
    foreign = _session_for_player(controller.turn, player_id=dag.player_id)
    dag.scores_scheduler.enqueue_tier_ladder(foreign)
    holder = dag.scores_scheduler.row_run_for_player(controller.scope, dag.player_id)
    assert holder is not None and holder.run_id == foreign.run_id
    assert dag.player_id not in controller.scheduled_rows
    replaced_scores = dag.orchestrator.nodes[scores_scope]
    waiting_fleet = dag.orchestrator.nodes[fleet_scope]

    start = _turn_backfill_on_and_settle(dag, stream)
    ensurer.join(timeout=WAIT_SECONDS)

    assert foreign.cancel_token.is_cancelled()
    assert replaced_scores.state == "failed"
    assert dag.orchestrator.nodes[scores_scope] is not replaced_scores
    assert dag.orchestrator.nodes[fleet_scope] is waiting_fleet
    assert waiting_fleet.state == "complete"
    assert ensured["states"] == ["complete"]
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    assert dag.player_id in controller.scheduled_rows
    stream.end(dag)
    toggled = stream.settled_row(start)
    assert toggled.terminal["type"] == "complete"
    assert toggled.evidence_gaps == []
