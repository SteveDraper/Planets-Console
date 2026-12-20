"""Count collapse caps each class at implied plus unretired scoreboard departures."""

from __future__ import annotations

from dataclasses import replace

from api.analytics.fleet.approximate_fleet import terminal_fleet_ledger
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetCountDiscrepancy,
    FleetFieldKnown,
    FleetShipClass,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.models.game import TurnInfo
from api.models.player import ScoreChangeSource

from tests.fleet_fixtures import fleet_turn_context, single_ship_turn, unobserved_placeholder

PLAYER_ID = 8
_HULL_BY_CLASS: dict[FleetShipClass, int] = {"warship": 1, "freighter": 15}


def _turn(
    turn_number: int,
    ship_class: FleetShipClass,
    *,
    implied: int,
    change: int,
) -> TurnInfo:
    """A shell turn with no sightings whose row implies ``implied`` ships of the class."""
    turn = single_ship_turn(turn_number=turn_number, ship_id=99, owner_id=PLAYER_ID, x=0, y=0)
    is_warship = ship_class == "warship"
    score = replace(
        turn.scores[0],
        ownerid=PLAYER_ID,
        turn=turn_number,
        change_source=ScoreChangeSource.REPORTED,
        capitalships=implied if is_warship else 0,
        shipchange=change if is_warship else 0,
        freighters=0 if is_warship else implied,
        freighterchange=0 if is_warship else change,
    )
    return replace(
        turn,
        ships=[],
        scores=[score],
        settings=replace(turn.settings, acceleratedturns=0),
    )


def _survivor(ship_class: FleetShipClass) -> FleetShipRecord:
    return FleetShipRecord(
        record_id="survivor",
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(1),
            hull=FleetFieldKnown(_HULL_BY_CLASS[ship_class]),
        ),
    )


def _prior(ship_class: FleetShipClass) -> FleetAcquisitionLedger:
    return FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        records=[
            unobserved_placeholder("placeholder", ship_class, built_scoreboard_turn=2),
            _survivor(ship_class),
        ],
    )


def _terminal(prior: FleetAcquisitionLedger, turn: TurnInfo) -> FleetAcquisitionLedger:
    return terminal_fleet_ledger(
        prior,
        fleet_turn_context(turn),
        game_id=turn.game.id,
        perspective=PLAYER_ID,
        inference_materialization=None,
    )


def _dispositions(ledger: FleetAcquisitionLedger) -> dict[str, str]:
    return {record.record_id: record.disposition for record in ledger.records}


def test_loss_only_turn_keeps_the_departed_placeholder_and_shows_a_discrepancy() -> None:
    loss_turn = _terminal(_prior("warship"), _turn(5, "warship", implied=1, change=-1))
    next_turn = _terminal(loss_turn, _turn(6, "warship", implied=1, change=0))

    assert _dispositions(loss_turn) == {"placeholder": "active", "survivor": "active"}
    assert loss_turn.discrepancy == FleetCountDiscrepancy(
        host_turn=5, active_row_count=2, scoreboard_implied_count=1
    )
    assert _dispositions(next_turn) == {"placeholder": "active", "survivor": "active"}
    assert next_turn.discrepancy == FleetCountDiscrepancy(
        host_turn=6, active_row_count=2, scoreboard_implied_count=1
    )


def test_gift_only_turn_does_not_merge_the_placeholder() -> None:
    ledger = _terminal(_prior("freighter"), _turn(5, "freighter", implied=1, change=-1))

    assert _dispositions(ledger) == {"placeholder": "active", "survivor": "active"}


def test_genuine_duplicate_still_collapses() -> None:
    ledger = _terminal(_prior("warship"), _turn(5, "warship", implied=1, change=0))

    assert _dispositions(ledger) == {"placeholder": "merged", "survivor": "active"}
    assert ledger.discrepancy is None
