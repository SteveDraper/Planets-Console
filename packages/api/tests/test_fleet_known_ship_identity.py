"""Tests for known-ship-id lookup and identity rules."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.field_constraints import built_turn_agreement
from api.analytics.fleet.known_ship_identity import (
    active_row_with_known_ship_id,
    foreign_transfer_agreement,
    hull_admits,
    known_id_transfer_agreement,
    ship_identity_agreement,
)
from api.analytics.fleet.types import (
    BuiltTurnAgreement,
    FleetAcquisitionLedger,
    FleetFieldBounded,
    FleetFieldConstraint,
    FleetFieldKnown,
    FleetFieldOptions,
    FleetFieldUnknown,
    FleetLastSeen,
    FleetShipDisposition,
    FleetShipRecord,
    FleetShipRecordFields,
    TransferBuiltTurnAgreement,
)
from api.exceptions import FleetLedgerInvariantError
from api.models.ship import Ship

from tests.fleet_fixtures import single_ship_turn

SHIP_ID = 8
HULL_ID = 16
LAST_SEEN_TURN = 10
PLAYER_ID = 7


def _sighting(*, hull_id: int = HULL_ID, built_turn: int = 0) -> Ship:
    ship = single_ship_turn(
        turn_number=12, ship_id=SHIP_ID, owner_id=3, x=1000, y=2000, hull_id=hull_id
    ).ships[0]
    return replace(ship, turn=built_turn)


def _record(
    *,
    record_id: str = "row",
    ship_id: FleetFieldConstraint | None = None,
    hull: FleetFieldConstraint | None = None,
    built_turn: FleetFieldConstraint | None = None,
    disposition: FleetShipDisposition = "active",
    last_seen_turn: int | None = LAST_SEEN_TURN,
) -> FleetShipRecord:
    return FleetShipRecord(
        record_id=record_id,
        disposition=disposition,
        fields=FleetShipRecordFields(
            ship_id=ship_id if ship_id is not None else FleetFieldKnown(SHIP_ID),
            hull=hull if hull is not None else FleetFieldKnown(HULL_ID),
            built_turn=built_turn if built_turn is not None else FleetFieldUnknown(),
        ),
        last_seen=(
            FleetLastSeen(turn=last_seen_turn, x=1000, y=2000)
            if last_seen_turn is not None
            else None
        ),
    )


def test_active_row_with_known_ship_id_skips_retired_and_unknown_rows() -> None:
    traded = _record(record_id="traded", disposition="traded")
    bounded = _record(record_id="bounded", ship_id=FleetFieldBounded(operator="lte", value=20))
    active = _record(record_id="active")
    other = _record(record_id="other", ship_id=FleetFieldKnown(9))
    ledger = FleetAcquisitionLedger(player_id=1, records=[traded, bounded, other, active])

    assert active_row_with_known_ship_id(ledger, SHIP_ID) is active
    assert active_row_with_known_ship_id(ledger, 99) is None


@pytest.mark.parametrize(
    ("hull", "expected"),
    [
        (FleetFieldKnown(HULL_ID), True),
        (FleetFieldKnown(HULL_ID + 1), False),
        (FleetFieldUnknown(), True),
    ],
)
def test_hull_admits(hull: FleetFieldConstraint, expected: bool) -> None:
    assert hull_admits(_record(hull=hull), HULL_ID) is expected


@pytest.mark.parametrize(
    ("constraint", "observed", "expected"),
    [
        (FleetFieldKnown(5), None, "unknown"),
        (FleetFieldUnknown(), 5, "unknown"),
        (FleetFieldKnown(5), 5, "agrees"),
        (FleetFieldKnown(5), 6, "disagrees"),
        (FleetFieldOptions(values=(4, 5, 6)), 5, "agrees"),
        (FleetFieldOptions(values=(4, 5, 6)), 7, "disagrees"),
    ],
)
def test_built_turn_agreement(
    constraint: FleetFieldConstraint,
    observed: int | None,
    expected: BuiltTurnAgreement,
) -> None:
    assert built_turn_agreement(_record(built_turn=constraint), observed) == expected


def test_age_rule_detects_a_recycled_id_against_an_unknown_built_turn() -> None:
    record = _record(built_turn=FleetFieldUnknown())

    assert ship_identity_agreement(record, _sighting(built_turn=LAST_SEEN_TURN + 1)) == "disagrees"


def test_age_rule_admits_a_ship_built_on_its_last_seen_turn() -> None:
    record = _record(built_turn=FleetFieldUnknown())

    assert ship_identity_agreement(record, _sighting(built_turn=LAST_SEEN_TURN)) == "unknown"


def test_transfer_with_an_earlier_visible_built_turn_agrees() -> None:
    record = _record(built_turn=FleetFieldKnown(4))

    assert ship_identity_agreement(record, _sighting(built_turn=4)) == "agrees"


def test_ship_identity_agreement_without_last_seen_raises() -> None:
    record = _record(last_seen_turn=None)

    with pytest.raises(FleetLedgerInvariantError):
        ship_identity_agreement(record, _sighting())


@pytest.mark.parametrize(
    ("hull", "built_turn", "sighting", "expected"),
    [
        (FleetFieldKnown(HULL_ID), FleetFieldUnknown(), _sighting(), "unknown"),
        (FleetFieldUnknown(), FleetFieldUnknown(), _sighting(hull_id=HULL_ID + 1), "unknown"),
        (FleetFieldKnown(HULL_ID), FleetFieldKnown(4), _sighting(built_turn=4), "agrees"),
        (FleetFieldKnown(HULL_ID), FleetFieldUnknown(), _sighting(hull_id=HULL_ID + 1), None),
        (FleetFieldKnown(HULL_ID), FleetFieldKnown(4), _sighting(built_turn=5), None),
        (
            FleetFieldKnown(HULL_ID),
            FleetFieldUnknown(),
            _sighting(built_turn=LAST_SEEN_TURN + 1),
            None,
        ),
    ],
    ids=[
        "shared-hull-no-built-turn",
        "unknown-hull-admits",
        "built-turn-agrees",
        "different-hull",
        "built-turn-disagrees",
        "built-after-last-seen",
    ],
)
def test_known_id_transfer_agreement(
    hull: FleetFieldConstraint,
    built_turn: FleetFieldConstraint,
    sighting: Ship,
    expected: TransferBuiltTurnAgreement | None,
) -> None:
    record = _record(hull=hull, built_turn=built_turn)

    assert known_id_transfer_agreement(record, sighting) == expected


@pytest.mark.parametrize(
    ("record", "ship", "expected"),
    [
        (_record(), _sighting(), "unknown"),
        (_record(built_turn=FleetFieldKnown(4)), _sighting(built_turn=4), "agrees"),
        (_record(ship_id=FleetFieldKnown(SHIP_ID + 1)), _sighting(), None),
        (_record(ship_id=FleetFieldBounded(operator="lte", value=20)), _sighting(), None),
        (_record(), replace(_sighting(), turnkilled=12), None),
        (_record(hull=FleetFieldUnknown()), _sighting(hull_id=0), None),
        (_record(), replace(_sighting(), ownerid=0), None),
        (_record(), replace(_sighting(), ownerid=PLAYER_ID), None),
        (_record(), _sighting(hull_id=HULL_ID + 1), None),
    ],
    ids=[
        "foreign-same-hull",
        "foreign-same-built-turn",
        "other-ship-id",
        "ship-id-not-known",
        "killed",
        "no-hull",
        "no-owner",
        "own-owner",
        "recycled-id",
    ],
)
def test_foreign_transfer_agreement(
    record: FleetShipRecord,
    ship: Ship,
    expected: TransferBuiltTurnAgreement | None,
) -> None:
    assert foreign_transfer_agreement(record, ship, PLAYER_ID) == expected
