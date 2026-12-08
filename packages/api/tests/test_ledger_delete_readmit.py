"""An open fleet row whose ledger a Recompute or a stored turn deleted runs again.

On the production DAG (``production_dag_harness``). The harness scoreboard is
quiet, so its solves admit no solution and no held-solution wake hides a row
that nothing re-admitted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID

from tests.production_dag_harness import STREAM_TURN, ProductionDag, build_production_dag
from tests.production_dag_streams import open_stream, settle
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


def _record_held_wakes(dag: ProductionDag, monkeypatch) -> list[object]:
    """Record each held-solution update in place of the wake it would start."""
    held: list[object] = []
    monkeypatch.setattr(dag.scores_scheduler, "_on_held_solutions_updated", held.append)
    return held


def _store_the_stream_turn_again(dag: ProductionDag) -> None:
    dag.game.forget_turns([STREAM_TURN])
    dag.game.store_turn_outside_any_root_plan(STREAM_TURN)


def _recompute_the_stream_turn(dag: ProductionDag) -> None:
    dag.game.stack.analytics.recompute_scores_inference(GAME_ID, PERSPECTIVE, STREAM_TURN)


@pytest.mark.parametrize("backfill", [True, False], ids=["backfill on", "backfill off"])
@pytest.mark.parametrize(
    "delete_ledgers",
    [_recompute_the_stream_turn, _store_the_stream_turn_again],
    ids=["recompute", "turn stored again"],
)
def test_a_settled_fleet_row_runs_again_to_its_terminal(
    dag, monkeypatch, delete_ledgers: Callable[[ProductionDag], None], backfill
):
    held = _record_held_wakes(dag, monkeypatch)
    dag.set_backfill_earlier_turns(backfill)
    stream = open_stream(dag, FLEET_ANALYTIC_ID)
    settle(dag, stream)
    settled = stream.settled_row()
    start = len(stream.events)

    delete_ledgers(dag)
    assert dag.fleet.peek_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id) is None
    settle(dag, stream, start)

    assert stream.settled_row(start) == settled
    assert settled.terminal == {"type": "complete", "isFinal": backfill}
    assert dag.fleet.peek_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id) is not None
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id) is backfill
    assert held == []
    stream.end(dag)


def _known_ship_ids(event: dict) -> set[int]:
    ship_ids = (record["fields"]["shipId"] for record in event["ledger"]["records"])
    return {ship_id["value"] for ship_id in ship_ids if ship_id["kind"] == "known"}


def test_a_turn_stored_again_repaints_the_row_with_the_new_turns_ships(dag, monkeypatch):
    held = _record_held_wakes(dag, monkeypatch)
    stream = open_stream(dag, FLEET_ANALYTIC_ID)
    settle(dag, stream)
    start = len(stream.events)
    sample = dag.game.turns.sample_turn
    new_ship = replace(
        sample.ships[0], id=max(ship.id for ship in sample.ships) + 1, ownerid=dag.player_id
    )
    assert not any(
        new_ship.id in _known_ship_ids(event) for event in stream.events if "ledger" in event
    )
    dag.game.turns.sample_turn = replace(sample, ships=[*sample.ships, new_ship])

    _store_the_stream_turn_again(dag)
    settle(dag, stream, start)

    repaint = next(event for event in stream.events[start:] if event["type"] == "roster_paint")
    ledger_paint = [event for event in stream.events[start:] if event["type"] == "ledger_updated"]
    assert new_ship.id in _known_ship_ids(repaint)
    assert new_ship.id in _known_ship_ids(ledger_paint[-1])
    assert held == []
    stream.end(dag)
