"""Fleet scoreboard departures: recording, charging and unretired drops."""

from __future__ import annotations

from dataclasses import replace
from typing import get_args

import pytest
from api.analytics.fleet.approximate_fleet import (
    approximate_fleet_ledger,
    fleet_ledger_after_prior,
    start_turn_ledger,
    terminal_fleet_ledger,
)
from api.analytics.fleet.scoreboard_departures import (
    _CHARGE_MODE,
    _MODE_WINDOW,
    charge_departure,
    record_scoreboard_departures,
    unretired_drops,
)
from api.analytics.fleet.types import (
    ChargeMode,
    FleetAcquisitionLedger,
    FleetLastSeen,
    FleetRetiredLost,
    FleetRetirement,
    FleetRetirementSource,
    FleetScoreboardDeparture,
    FleetShipClass,
    FleetShipRecord,
    RetirableRecord,
)
from api.concepts.accelerated_scoreboard_split import (
    REPORTED_HOST_TURN_SEGMENT_ID,
    accelerated_inference_segments,
)
from api.exceptions import FleetLedgerInvariantError
from api.models.game import TurnInfo
from api.models.player import Score, ScoreChangeSource
from api_test_support.fleet_compute_services_helpers import fleet_turn_reads_over

from tests.fixtures.military_score_inference import (
    score_with_cleared_columns,
    turn_with_scoreboard,
)
from tests.fleet_fixtures import fleet_turn_context

PLAYER_ID = 7
_SOURCE: FleetRetirementSource = "scores.inference"
_TRIM_SOURCE: FleetRetirementSource = "fleet.donor_trim"


def _row(
    template: Score,
    *,
    turn: int,
    shipchange: int = 0,
    freighterchange: int = 0,
    source: ScoreChangeSource = ScoreChangeSource.REPORTED,
) -> Score:
    return score_with_cleared_columns(
        template,
        ownerid=PLAYER_ID,
        turn=turn,
        change_source=source,
        capitalships=5,
        shipchange=shipchange,
        freighters=5,
        freighterchange=freighterchange,
        planets=3,
        planetchange=0,
        starbases=1,
        starbasechange=0,
        militaryscore=4000,
        militarychange=0,
    )


def _board(
    sample_turn: TurnInfo,
    turn_number: int,
    *,
    accelerated: int = 0,
    **row_fields,
) -> TurnInfo:
    row = _row(sample_turn.scores[0], turn=turn_number, **row_fields)
    return turn_with_scoreboard(
        sample_turn,
        turn_number=turn_number,
        acceleratedturns=accelerated,
        scores=[row],
        ships=[],
    )


def _recorded(turn: TurnInfo) -> list[FleetScoreboardDeparture]:
    ledger = FleetAcquisitionLedger(player_id=PLAYER_ID)
    record_scoreboard_departures(ledger, turn)
    return ledger.scoreboard_departures


def _departure(turn: int, *, warships: int = 0, freighters: int = 0) -> FleetScoreboardDeparture:
    return FleetScoreboardDeparture(scoreboard_turn=turn, warships=warships, freighters=freighters)


def _retired(
    record_id: str,
    ship_class: FleetShipClass,
    charged_departure_turn: int | None,
) -> FleetShipRecord:
    return FleetShipRecord(
        record_id=record_id,
        disposition="lost",
        retirement=FleetRetirement(
            outcome=FleetRetiredLost(),
            turn=6,
            source=_SOURCE,
            ship_class=ship_class,
            charged_departure_turn=charged_departure_turn,
        ),
    )


def _retirable(ship_class: FleetShipClass, *, last_seen_turn: int | None = None) -> RetirableRecord:
    last_seen = None if last_seen_turn is None else FleetLastSeen(turn=last_seen_turn, x=0, y=0)
    return RetirableRecord(
        record=FleetShipRecord(record_id="leaving", last_seen=last_seen), ship_class=ship_class
    )


# --- record_scoreboard_departures (R1) ---------------------------------------


def test_normal_row_records_its_drops_keyed_by_the_shell_turn(sample_turn) -> None:
    turn = _board(sample_turn, 6, shipchange=-2, freighterchange=-1)

    assert _recorded(turn) == [_departure(6, warships=2, freighters=1)]


def test_first_reliable_accelerated_row_records_the_reported_host_turn_segment(
    sample_turn,
) -> None:
    turn = _board(sample_turn, 3, accelerated=3, shipchange=-1)
    score = turn.scores[0]
    segments = accelerated_inference_segments(score, turn)
    assert segments is not None
    reported = segments[-1]
    assert reported.segment_id == REPORTED_HOST_TURN_SEGMENT_ID

    assert _recorded(turn) == [
        _departure(
            reported.scoreboard_turn,
            warships=max(0, -reported.warship_delta),
            freighters=max(0, -reported.freighter_delta),
        )
    ]


@pytest.mark.parametrize("source", [ScoreChangeSource.UNKNOWN, ScoreChangeSource.JOINED])
def test_row_without_known_changes_records_nothing(sample_turn, source) -> None:
    turn = _board(sample_turn, 6, shipchange=-2, source=source)

    assert _recorded(turn) == []


def test_unreliable_accelerated_row_records_nothing(sample_turn) -> None:
    turn = _board(sample_turn, 2, accelerated=4, shipchange=-1)

    assert _recorded(turn) == []


def test_missing_row_records_nothing(sample_turn) -> None:
    turn = replace(_board(sample_turn, 6, shipchange=-1), scores=())

    assert _recorded(turn) == []


@pytest.mark.parametrize(
    ("shipchange", "freighterchange", "expected"),
    [
        pytest.param(-1, 0, _departure(6, warships=1), id="loss-only"),
        pytest.param(0, -2, _departure(6, freighters=2), id="gift-only"),
        pytest.param(1, -1, _departure(6, freighters=1), id="warship-build-freighter-drop"),
    ],
)
def test_drops_are_read_per_class_with_no_build_filter(
    sample_turn, shipchange, freighterchange, expected
) -> None:
    turn = _board(sample_turn, 6, shipchange=shipchange, freighterchange=freighterchange)

    assert _recorded(turn) == [expected]


def test_row_with_no_drop_records_nothing(sample_turn) -> None:
    # A same-class build and loss on one turn net to zero in the change column.
    turn = _board(sample_turn, 6, shipchange=0, freighterchange=2)

    assert _recorded(turn) == []


def test_recording_a_present_turn_raises(sample_turn) -> None:
    turn = _board(sample_turn, 6, shipchange=-1)
    ledger = FleetAcquisitionLedger(player_id=PLAYER_ID)
    record_scoreboard_departures(ledger, turn)

    with pytest.raises(FleetLedgerInvariantError):
        record_scoreboard_departures(ledger, turn)
    assert ledger.scoreboard_departures == [_departure(6, warships=1)]


# --- charge_departure (R2) ---------------------------------------------------


def test_exact_turn_charges_the_entry_at_the_retirement_turn() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        scoreboard_departures=[_departure(5, warships=1), _departure(6, warships=1)],
    )

    assert charge_departure(ledger, _retirable("warship"), turn=6, source=_SOURCE) == 6


def test_exact_turn_with_no_room_in_the_class_is_unbacked() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        records=[_retired("gone", "warship", 6)],
        scoreboard_departures=[_departure(5, warships=1), _departure(6, warships=1, freighters=1)],
    )

    assert charge_departure(ledger, _retirable("warship"), turn=6, source=_SOURCE) is None
    assert charge_departure(ledger, _retirable("freighter"), turn=6, source=_SOURCE) == 6


def test_exact_turn_with_no_entry_is_unbacked() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID, scoreboard_departures=[_departure(5, warships=1)]
    )

    assert charge_departure(ledger, _retirable("warship"), turn=6, source=_SOURCE) is None


def test_after_last_seen_charges_the_earliest_entry_with_room_after_last_seen() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        records=[_retired("gone", "warship", 5)],
        scoreboard_departures=[
            _departure(4, warships=1),
            _departure(5, warships=1),
            _departure(6, freighters=1),
            _departure(7, warships=1),
            _departure(8, warships=1),
        ],
    )

    retirable = _retirable("warship", last_seen_turn=4)

    assert charge_departure(ledger, retirable, turn=8, source=_TRIM_SOURCE) == 7


def test_after_last_seen_does_not_charge_an_open_entry_at_or_before_last_seen() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        scoreboard_departures=[_departure(3, warships=1), _departure(5, warships=1)],
    )

    retirable = _retirable("warship", last_seen_turn=5)

    assert charge_departure(ledger, retirable, turn=8, source=_TRIM_SOURCE) is None


def test_after_last_seen_does_not_charge_an_entry_after_the_retirement_turn() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID, scoreboard_departures=[_departure(9, warships=1)]
    )

    retirable = _retirable("warship", last_seen_turn=5)

    assert charge_departure(ledger, retirable, turn=8, source=_TRIM_SOURCE) is None


def test_after_last_seen_with_no_room_in_the_window_is_unbacked() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        records=[_retired("gone", "freighter", 6)],
        scoreboard_departures=[_departure(6, warships=1, freighters=1)],
    )

    retirable = _retirable("freighter", last_seen_turn=5)

    assert charge_departure(ledger, retirable, turn=8, source=_TRIM_SOURCE) is None


def test_after_last_seen_without_a_last_seen_raises() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID, scoreboard_departures=[_departure(6, warships=1)]
    )

    with pytest.raises(FleetLedgerInvariantError):
        charge_departure(ledger, _retirable("warship"), turn=8, source=_TRIM_SOURCE)


def test_every_source_has_a_charge_mode_and_every_mode_a_window() -> None:
    assert set(_CHARGE_MODE) == set(get_args(FleetRetirementSource))
    assert set(_MODE_WINDOW) == set(ChargeMode)


# --- unretired_drops (R3) ----------------------------------------------------


def test_unretired_drops_subtract_charged_retirements_per_class() -> None:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        records=[
            _retired("charged", "warship", 5),
            _retired("unbacked", "warship", None),
            _retired("freighter", "freighter", 6),
            FleetShipRecord(record_id="active"),
        ],
        scoreboard_departures=[
            _departure(5, warships=2),
            _departure(6, warships=1, freighters=1),
        ],
    )

    assert unretired_drops(ledger, "warship") == 2
    assert unretired_drops(ledger, "freighter") == 0


def test_ledger_with_no_departures_has_no_unretired_drops() -> None:
    assert unretired_drops(FleetAcquisitionLedger(player_id=PLAYER_ID), "warship") == 0


# --- materialization ---------------------------------------------------------


def _terminal(prior: FleetAcquisitionLedger, turn: TurnInfo) -> FleetAcquisitionLedger:
    return terminal_fleet_ledger(
        prior,
        fleet_turn_context(turn),
        game_id=turn.game.id,
        perspective=turn.player.id,
        inference_materialization=None,
    )


def test_start_turn_ledger_copies_the_prior_and_records_this_turn(sample_turn) -> None:
    prior = FleetAcquisitionLedger(
        player_id=PLAYER_ID, scoreboard_departures=[_departure(5, freighters=1)]
    )

    ledger = start_turn_ledger(prior, _board(sample_turn, 6, shipchange=-1))

    assert ledger.scoreboard_departures == [_departure(5, freighters=1), _departure(6, warships=1)]
    assert prior.scoreboard_departures == [_departure(5, freighters=1)]


def test_approximate_turn_then_terminal_next_turn_keeps_the_approximate_entry(
    sample_turn,
) -> None:
    turn5 = _board(sample_turn, 5, shipchange=-1)
    turn6 = _board(sample_turn, 6, freighterchange=-1)

    approximate = approximate_fleet_ledger(
        FleetAcquisitionLedger(player_id=PLAYER_ID),
        fleet_turn_context(turn5),
        perspective=turn5.player.id,
    )
    terminal = _terminal(approximate, turn6)

    assert approximate.scoreboard_departures == [_departure(5, warships=1)]
    assert terminal.scoreboard_departures == [
        _departure(5, warships=1),
        _departure(6, freighters=1),
    ]


def test_chain_carries_every_entry_forward(sample_turn) -> None:
    boards = {
        4: _board(sample_turn, 4, shipchange=-1),
        5: _board(sample_turn, 5),
        6: _board(sample_turn, 6, freighterchange=-2),
    }
    ledger = FleetAcquisitionLedger(player_id=PLAYER_ID)
    for turn_number, turn in boards.items():
        ledger, _ = fleet_ledger_after_prior(
            ledger,
            fleet_turn_context(turn),
            prior_is_ensure_final=True,
            game_id=turn.game.id,
            perspective=turn.player.id,
            player_id=PLAYER_ID,
            turns=fleet_turn_reads_over(boards.get),
            inference_materialization=None,
        )
        assert [entry.scoreboard_turn for entry in ledger.scoreboard_departures] == [
            entry_turn for entry_turn in (4, 6) if entry_turn <= turn_number
        ]

    assert ledger.scoreboard_departures == [
        _departure(4, warships=1),
        _departure(6, freighters=2),
    ]
