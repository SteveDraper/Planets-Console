"""Donor trim through the approximate and terminal fleet materializations."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.approximate_fleet import approximate_fleet_ledger, terminal_fleet_ledger
from api.analytics.fleet.field_constraints import known_ship_id_value
from api.analytics.fleet.types import (
    DONOR_TRIM_EVENT_SOURCE,
    FleetAcquisitionLedger,
    FleetCountDiscrepancy,
    FleetFieldKnown,
    FleetLastSeen,
    FleetRetiredTraded,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.models.game import TurnInfo
from api.models.player import ScoreChangeSource
from api.models.ship import Ship

from tests.fleet_fixtures import single_ship_turn

DONOR_ID = 8
RECIPIENT_ID = 3
GIFT_TURN = 12
GIVEN_SHIP_ID = 8
KEPT_SHIP_ID = 9
FREIGHTER_HULL_ID = 15
WARSHIP_HULL_ID = 1
GIVEN_BUILT_TURN = 5
# A third player whose fleet keeps the scoreboard's max ship-id bound above the ids used here.
BYSTANDER_ID = 4
BYSTANDER_WARSHIPS = 20


def _sighting(
    ship_id: int,
    *,
    owner_id: int,
    turn_number: int,
    hull_id: int = FREIGHTER_HULL_ID,
    built_turn: int = GIVEN_BUILT_TURN,
) -> Ship:
    ship = single_ship_turn(
        turn_number=turn_number,
        ship_id=ship_id,
        owner_id=owner_id,
        x=1000,
        y=2000,
        hull_id=hull_id,
    ).ships[0]
    return replace(ship, turn=built_turn)


def _turn(
    turn_number: int,
    *,
    freighters: dict[int, tuple[int, int]],
    ships: list[Ship],
) -> TurnInfo:
    """A shell turn whose rows give each player (implied freighters, freighter change).

    A bystander row with a steady warship fleet is always present.
    """
    turn = single_ship_turn(turn_number=turn_number, ship_id=1, owner_id=DONOR_ID, x=0, y=0)
    template = replace(
        turn.scores[0],
        turn=turn_number,
        change_source=ScoreChangeSource.REPORTED,
        capitalships=0,
        shipchange=0,
        freighters=0,
        freighterchange=0,
    )
    scores = [
        replace(template, ownerid=player_id, freighters=implied, freighterchange=change)
        for player_id, (implied, change) in freighters.items()
    ]
    scores.append(replace(template, ownerid=BYSTANDER_ID, capitalships=BYSTANDER_WARSHIPS))
    return replace(
        turn,
        ships=ships,
        scores=scores,
        settings=replace(turn.settings, acceleratedturns=0),
    )


def _known_freighter(record_id: str, ship_id: int) -> FleetShipRecord:
    return FleetShipRecord(
        record_id=record_id,
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(ship_id),
            hull=FleetFieldKnown(FREIGHTER_HULL_ID),
            built_turn=FleetFieldKnown(GIVEN_BUILT_TURN),
        ),
        last_seen=FleetLastSeen(turn=GIFT_TURN - 1, x=1000, y=2000),
    )


def _donor_prior() -> FleetAcquisitionLedger:
    return FleetAcquisitionLedger(
        player_id=DONOR_ID,
        records=[
            _known_freighter("given", GIVEN_SHIP_ID),
            _known_freighter("kept", KEPT_SHIP_ID),
        ],
    )


def _gift_sighting(turn_number: int = GIFT_TURN) -> Ship:
    return _sighting(GIVEN_SHIP_ID, owner_id=RECIPIENT_ID, turn_number=turn_number)


def _terminal(
    prior: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    perspective: int = RECIPIENT_ID,
) -> FleetAcquisitionLedger:
    return terminal_fleet_ledger(
        prior,
        turn,
        game_id=turn.game.id,
        perspective=perspective,
        inference_materialization=None,
    )


def _by_id(ledger: FleetAcquisitionLedger) -> dict[str, FleetShipRecord]:
    return {record.record_id: record for record in ledger.records}


def _active_count(ledger: FleetAcquisitionLedger) -> int:
    return sum(1 for record in ledger.records if record.disposition == "active")


def _disposition_changes(record: FleetShipRecord) -> int:
    return sum(1 for event in record.events if event.kind == "disposition_change")


def _assert_traded_on(record: FleetShipRecord, *, turn: int, charged: int | None) -> None:
    assert record.disposition == "traded"
    assert record.retirement is not None
    assert record.retirement.outcome == FleetRetiredTraded(counterparty_player_id=RECIPIENT_ID)
    assert record.retirement.source == DONOR_TRIM_EVENT_SOURCE
    assert record.retirement.turn == turn
    assert record.retirement.charged_departure_turn == charged
    assert _disposition_changes(record) == 1


def test_gift_seen_under_the_recipient_on_the_gift_turn_is_traded() -> None:
    turn = _turn(
        GIFT_TURN,
        freighters={DONOR_ID: (1, -1), RECIPIENT_ID: (1, 1)},
        ships=[_gift_sighting()],
    )

    donor = _terminal(_donor_prior(), turn)
    recipient = _terminal(FleetAcquisitionLedger(player_id=RECIPIENT_ID), turn)

    _assert_traded_on(_by_id(donor)["given"], turn=GIFT_TURN, charged=GIFT_TURN)
    assert _by_id(donor)["kept"].disposition == "active"
    assert donor.discrepancy is None
    assert _active_count(donor) == 1
    recipient_active = [record for record in recipient.records if record.disposition == "active"]
    assert [known_ship_id_value(record) for record in recipient_active] == [GIVEN_SHIP_ID]
    assert all(record.retirement is None for record in recipient.records)


def test_gift_first_seen_turns_later_is_culled_then_and_charged_to_the_gift_turn() -> None:
    gift_turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[])
    sighting_turn = _turn(
        GIFT_TURN + 2,
        freighters={DONOR_ID: (1, 0)},
        ships=[_gift_sighting(GIFT_TURN + 2)],
    )

    after_gift = _terminal(_donor_prior(), gift_turn)
    quiet = _terminal(after_gift, _turn(GIFT_TURN + 1, freighters={DONOR_ID: (1, 0)}, ships=[]))
    after_sighting = _terminal(quiet, sighting_turn)

    assert {record.disposition for record in after_gift.records} == {"active"}
    assert {record.disposition for record in quiet.records} == {"active"}
    _assert_traded_on(_by_id(after_sighting)["given"], turn=GIFT_TURN + 2, charged=GIFT_TURN)
    assert _active_count(after_sighting) == 1
    assert after_sighting.discrepancy is None


@pytest.mark.parametrize(
    "sighting",
    [
        _sighting(
            GIVEN_SHIP_ID,
            owner_id=RECIPIENT_ID,
            turn_number=GIFT_TURN,
            hull_id=WARSHIP_HULL_ID,
            built_turn=0,
        ),
        _sighting(
            GIVEN_SHIP_ID,
            owner_id=RECIPIENT_ID,
            turn_number=GIFT_TURN,
            built_turn=GIFT_TURN,
        ),
    ],
    ids=["different-hull", "built-after-last-seen"],
)
def test_recycled_id_is_not_trimmed(sighting: Ship) -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[sighting])

    donor = _terminal(_donor_prior(), turn)

    assert all(record.retirement is None for record in donor.records)
    assert _by_id(donor)["given"].disposition == "active"


def test_approximate_ledger_trims_and_its_discrepancy_clears() -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[_gift_sighting()])

    donor = approximate_fleet_ledger(_donor_prior(), turn, perspective=RECIPIENT_ID)

    _assert_traded_on(_by_id(donor)["given"], turn=GIFT_TURN, charged=GIFT_TURN)
    assert donor.discrepancy is None


def test_terminal_replacement_of_an_approximate_turn_retires_once() -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[_gift_sighting()])
    prior = _donor_prior()

    approximate_fleet_ledger(prior, turn, perspective=RECIPIENT_ID)
    terminal = _terminal(prior, turn)

    _assert_traded_on(_by_id(terminal)["given"], turn=GIFT_TURN, charged=GIFT_TURN)


def test_next_turn_does_not_trim_again() -> None:
    gift_turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[_gift_sighting()])
    next_turn = _turn(
        GIFT_TURN + 1,
        freighters={DONOR_ID: (1, 0)},
        ships=[_gift_sighting(GIFT_TURN + 1)],
    )

    after_next = _terminal(_terminal(_donor_prior(), gift_turn), next_turn)

    _assert_traded_on(_by_id(after_next)["given"], turn=GIFT_TURN, charged=GIFT_TURN)
    assert _active_count(after_next) == 1
    assert after_next.discrepancy is None


def test_gift_back_adds_an_active_row_and_leaves_the_traded_row() -> None:
    """With no scores refinement the return turn's placeholder has no option set to match.

    The sighting then opens a new row with its observed built turn, and count
    collapse merges the placeholder into it.
    """
    gift_turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[_gift_sighting()])
    return_turn_number = GIFT_TURN + 1
    return_turn = _turn(
        return_turn_number,
        freighters={DONOR_ID: (2, 1)},
        ships=[_sighting(GIVEN_SHIP_ID, owner_id=DONOR_ID, turn_number=return_turn_number)],
    )

    after_gift = _terminal(_donor_prior(), gift_turn)
    after_return = _terminal(after_gift, return_turn, perspective=DONOR_ID)

    _assert_traded_on(_by_id(after_return)["given"], turn=GIFT_TURN, charged=GIFT_TURN)
    returned = [
        record
        for record in after_return.records
        if record.disposition == "active" and known_ship_id_value(record) == GIVEN_SHIP_ID
    ]
    assert len(returned) == 1
    assert returned[0].fields.built_turn == FleetFieldKnown(GIVEN_BUILT_TURN)
    assert _active_count(after_return) == 2
    assert after_return.discrepancy is None


def test_swap_that_nets_to_zero_retires_unbacked_and_leaves_the_ledger_one_short() -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (2, 0)}, ships=[_gift_sighting()])

    donor = _terminal(_donor_prior(), turn)

    _assert_traded_on(_by_id(donor)["given"], turn=GIFT_TURN, charged=None)
    assert _active_count(donor) == 1
    assert donor.discrepancy is None


def test_untrimmed_gift_turn_shows_a_surplus() -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[])

    donor = approximate_fleet_ledger(_donor_prior(), turn, perspective=RECIPIENT_ID)

    assert donor.discrepancy == FleetCountDiscrepancy(
        host_turn=GIFT_TURN, active_row_count=2, scoreboard_implied_count=1
    )
