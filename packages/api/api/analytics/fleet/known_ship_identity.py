"""Identity rules for a fleet ship record with a known host ship id.

Decides which active record carries a known ship id and whether a sighting of
that id is the same ship (a transfer) rather than a recycled id or a new build.
"""

from __future__ import annotations

from api.analytics.fleet.field_constraints import (
    built_turn_agreement,
    known_positive_component_id,
    known_ship_id_value,
)
from api.analytics.fleet.types import (
    BuiltTurnAgreement,
    FleetAcquisitionLedger,
    FleetShipRecord,
    TransferBuiltTurnAgreement,
)
from api.exceptions import FleetLedgerInvariantError
from api.models.ship import Ship


def active_row_with_known_ship_id(
    ledger: FleetAcquisitionLedger,
    ship_id: int,
) -> FleetShipRecord | None:
    """The ledger's active record whose known ship id is ``ship_id``, if any.

    Ledger validation allows at most one such record, so the first match is the only one.
    """
    for record in ledger.records:
        if record.disposition == "active" and known_ship_id_value(record) == ship_id:
            return record
    return None


def observed_built_turn(ship: Ship) -> int | None:
    """The sighted ship's built turn, or None when the turn file does not show it (0)."""
    return ship.turn if ship.turn > 0 else None


def hull_admits(record: FleetShipRecord, observed_hull_id: int) -> bool:
    """Whether the record's hull admits an observed positive hull id.

    A known hull admits only an equal id; an unknown hull admits any.
    """
    known_hull_id = known_positive_component_id(record.fields.hull)
    return known_hull_id is None or known_hull_id == observed_hull_id


def ship_identity_agreement(record: FleetShipRecord, ship: Ship) -> BuiltTurnAgreement:
    """Built-turn agreement of the record with a sighting, including the age rule.

    An observed built turn later than the record's ``last_seen`` turn is a new build,
    since the record's ship already existed then, so it disagrees. A ship seen on
    the turn it was built may be the same ship, so equal turns do not disagree.

    Raises FleetLedgerInvariantError when the record was never seen: a known ship
    id comes only from a sighting.
    """
    if record.last_seen is None:
        raise FleetLedgerInvariantError(
            f"fleet record {record.record_id} has a known ship id but no last_seen"
        )
    built_turn = observed_built_turn(ship)
    if built_turn is not None and built_turn > record.last_seen.turn:
        return "disagrees"
    return built_turn_agreement(record, built_turn)


def known_id_transfer_agreement(
    record: FleetShipRecord,
    ship: Ship,
) -> TransferBuiltTurnAgreement | None:
    """The built-turn agreement of a sighting of the record's known ship id that is the same ship.

    None when the sighting is not the same ship: its hull is not admitted, or the
    built turn or age disagrees (a recycled id or a new build).
    ``ship.hullid`` must be positive.
    """
    if not hull_admits(record, ship.hullid):
        return None
    agreement = ship_identity_agreement(record, ship)
    if agreement == "disagrees":
        return None
    return agreement
