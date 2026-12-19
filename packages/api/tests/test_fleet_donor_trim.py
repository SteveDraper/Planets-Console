"""Unit tests for the donor trim pass over one ledger."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.donor_trim import apply_donor_trim
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.fleet.types import (
    DONOR_TRIM_EVENT_SOURCE,
    FleetAcquisitionLedger,
    FleetFieldConstraint,
    FleetFieldKnown,
    FleetFieldUnknown,
    FleetLastSeen,
    FleetRetiredTraded,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.models.game import TurnInfo
from api.models.ship import Ship

from tests.fleet_fixtures import single_ship_turn

PLAYER_ID = 8
RECIPIENT_ID = 3
TURN = 12
FREIGHTER_HULL_ID = 15
UNCATALOGED_HULL_ID = 16


def _turn(*ships: Ship) -> TurnInfo:
    turn = single_ship_turn(turn_number=TURN, ship_id=1, owner_id=PLAYER_ID, x=0, y=0)
    return replace(turn, ships=list(ships))


def _sighting(
    ship_id: int,
    *,
    owner_id: int = RECIPIENT_ID,
    hull_id: int = FREIGHTER_HULL_ID,
    turnkilled: int = 0,
) -> Ship:
    ship = single_ship_turn(
        turn_number=TURN, ship_id=ship_id, owner_id=owner_id, x=0, y=0, hull_id=hull_id
    ).ships[0]
    return replace(ship, turn=0, turnkilled=turnkilled)


def _known_row(
    record_id: str,
    ship_id: int,
    *,
    hull: FleetFieldConstraint | None = None,
) -> FleetShipRecord:
    return FleetShipRecord(
        record_id=record_id,
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(ship_id),
            hull=hull if hull is not None else FleetFieldKnown(FREIGHTER_HULL_ID),
        ),
        last_seen=FleetLastSeen(turn=TURN - 1, x=0, y=0),
    )


def _trim(records: list[FleetShipRecord], turn: TurnInfo) -> FleetAcquisitionLedger:
    ledger = FleetAcquisitionLedger(player_id=PLAYER_ID, records=records)
    apply_donor_trim(ledger, FleetTurnContext.from_turn(turn))
    return ledger


def _dispositions(ledger: FleetAcquisitionLedger) -> dict[str, str]:
    return {record.record_id: record.disposition for record in ledger.records}


def test_foreign_sighting_of_a_known_id_retires_only_that_row_traded() -> None:
    ledger = _trim(
        [_known_row("given", 8), _known_row("kept", 9)],
        _turn(_sighting(8)),
    )

    assert _dispositions(ledger) == {"given": "traded", "kept": "active"}
    given = ledger.records[0]
    assert given.retirement is not None
    assert given.retirement.outcome == FleetRetiredTraded(counterparty_player_id=RECIPIENT_ID)
    assert given.retirement.turn == TURN
    assert given.retirement.source == DONOR_TRIM_EVENT_SOURCE
    assert given.retirement.ship_class == "freighter"
    assert given.retirement.charged_departure_turn is None
    event = given.events[-1]
    assert event.kind == "disposition_change"
    assert event.payload["shipId"] == 8
    assert event.payload["hullId"] == FREIGHTER_HULL_ID
    assert event.payload["builtTurnAgreement"] == "unknown"


def test_each_sighting_retires_its_own_row() -> None:
    ledger = _trim(
        [_known_row("first", 8), _known_row("second", 9), _known_row("kept", 10)],
        _turn(_sighting(8), _sighting(9, owner_id=4)),
    )

    assert _dispositions(ledger) == {"first": "traded", "second": "traded", "kept": "active"}
    assert ledger.records[1].retirement is not None
    assert ledger.records[1].retirement.outcome == FleetRetiredTraded(counterparty_player_id=4)


@pytest.mark.parametrize(
    ("sighting", "row_hull"),
    [
        (_sighting(8, turnkilled=TURN), None),
        (_sighting(8, hull_id=0), FleetFieldUnknown()),
        (_sighting(8, owner_id=0), None),
        (_sighting(8, owner_id=PLAYER_ID), None),
    ],
    ids=["killed", "no-hull-on-unknown-hull-row", "no-owner", "own-owner"],
)
def test_skipped_sightings_leave_the_row_active(
    sighting: Ship,
    row_hull: FleetFieldConstraint | None,
) -> None:
    ledger = _trim([_known_row("row", 8, hull=row_hull)], _turn(sighting))

    assert _dispositions(ledger) == {"row": "active"}


def test_recycled_id_on_a_different_hull_is_not_trimmed() -> None:
    ledger = _trim([_known_row("row", 8)], _turn(_sighting(8, hull_id=1)))

    assert _dispositions(ledger) == {"row": "active"}


def test_row_of_unknown_class_retires_in_the_observed_hulls_class() -> None:
    ledger = _trim([_known_row("row", 8, hull=FleetFieldUnknown())], _turn(_sighting(8)))

    retirement = ledger.records[0].retirement
    assert retirement is not None
    assert retirement.ship_class == "freighter"


def test_row_of_unknown_class_with_an_uncataloged_observed_hull_is_skipped() -> None:
    ledger = _trim(
        [_known_row("row", 8, hull=FleetFieldUnknown())],
        _turn(_sighting(8, hull_id=UNCATALOGED_HULL_ID)),
    )

    assert _dispositions(ledger) == {"row": "active"}
