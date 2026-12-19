"""Semantic invariants of a fleet acquisition ledger, checked before it is persisted.

The codec checks structure only; these rules span records and departures. They
run once, at the start of ``FleetSnapshotPersistenceService.put_ledger``, never on
read: a stored body was checked before it was written.
"""

from __future__ import annotations

from collections import Counter
from typing import get_args

from api.analytics.fleet.field_constraints import known_ship_id_value
from api.analytics.fleet.scoreboard_departures import charged_retirements, departure_room
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetRetirementOutcome,
    FleetShipRecord,
)
from api.exceptions import FleetLedgerInvariantError

_RETIRED_DISPOSITIONS = frozenset(
    outcome.disposition for outcome in get_args(FleetRetirementOutcome)
)


def validate_fleet_ledger(ledger: FleetAcquisitionLedger) -> None:
    """Raise ``FleetLedgerInvariantError`` on the first invariant ``ledger`` violates.

    At most one active row per known ship id; a retirement exactly on lost and
    traded rows, with the row's disposition equal to its outcome; unique
    departure turns; every charge names an existing departure entry with room
    in the retirement's class.
    """
    for record in ledger.records:
        _validate_retirement(ledger, record)
    _validate_active_ship_ids(ledger)
    _validate_departures_and_charges(ledger)


def _invariant_error(ledger: FleetAcquisitionLedger, detail: str) -> FleetLedgerInvariantError:
    return FleetLedgerInvariantError(f"fleet ledger of player {ledger.player_id}: {detail}")


def _validate_retirement(ledger: FleetAcquisitionLedger, record: FleetShipRecord) -> None:
    is_retired = record.disposition in _RETIRED_DISPOSITIONS
    if is_retired != (record.retirement is not None):
        raise _invariant_error(
            ledger,
            f"record {record.record_id} is {record.disposition} "
            f"{'without' if is_retired else 'with'} a retirement",
        )
    retirement = record.retirement
    if retirement is not None and retirement.outcome.disposition != record.disposition:
        raise _invariant_error(
            ledger,
            f"record {record.record_id} is {record.disposition} but its retirement "
            f"outcome is {retirement.outcome.disposition}",
        )


def _validate_active_ship_ids(ledger: FleetAcquisitionLedger) -> None:
    active_ship_ids = Counter(
        ship_id
        for record in ledger.records
        if record.disposition == "active" and (ship_id := known_ship_id_value(record)) is not None
    )
    shared = sorted(ship_id for ship_id, count in active_ship_ids.items() if count > 1)
    if shared:
        raise _invariant_error(ledger, f"known ship ids {shared} have more than one active row")


def _validate_departures_and_charges(ledger: FleetAcquisitionLedger) -> None:
    departures_by_turn = {entry.scoreboard_turn: entry for entry in ledger.scoreboard_departures}
    if len(departures_by_turn) != len(ledger.scoreboard_departures):
        raise _invariant_error(ledger, "scoreboard departure turns repeat")
    charged = charged_retirements(ledger)
    for (departure_turn, ship_class), count in charged.items():
        entry = departures_by_turn.get(departure_turn)
        if entry is None:
            raise _invariant_error(
                ledger, f"retirements are charged to missing departure turn {departure_turn}"
            )
        if departure_room(entry, ship_class, charged) < 0:
            raise _invariant_error(
                ledger,
                f"{count} {ship_class} retirements are charged to departure turn "
                f"{departure_turn}, which dropped {entry.drops(ship_class)}",
            )
