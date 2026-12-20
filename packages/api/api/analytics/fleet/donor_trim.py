"""Donor trim: retire a player's row traded when its ship is sighted under another owner.

One pass over a turn's sightings after own-owner sighting match. A sighting of
ship S owned by another player B retires the player's active row with known
``shipId == S`` as traded to B, when the row's identity rules say the sighting
is the same ship (see ``known_ship_identity``).
"""

from __future__ import annotations

from api.analytics.fleet.disposition import FleetTradeSighting, retirable_record, retire_record
from api.analytics.fleet.known_ship_identity import (
    active_row_with_known_ship_id,
    known_id_transfer_agreement,
)
from api.analytics.fleet.ship_class import hull_ship_class, record_ship_class
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetRetiredTraded,
    FleetShipClass,
    FleetShipRecord,
)
from api.concepts.ship_id_holds import is_live_sighting
from api.concepts.turn_component_catalog import hulls_by_id
from api.exceptions import FleetLedgerInvariantError
from api.models.components import Hull
from api.models.ship import Ship


def apply_donor_trim(ledger: FleetAcquisitionLedger, turn_context: FleetTurnContext) -> None:
    """Retire as traded each active row whose known ship id this turn shows under another owner.

    Mutates ledger. Sightings that are killed, have no hull or owner, or belong to
    the ledger's player are skipped. The retirement class is the row's, else the
    observed hull's; a row of unknown class whose observed hull is not in the
    catalog is left active.
    """
    turn = turn_context.turn
    catalog_hulls = hulls_by_id(turn)
    for ship in turn.ships:
        if not _is_foreign_hulled_sighting(ship, ledger.player_id):
            continue
        record = active_row_with_known_ship_id(ledger, ship.id)
        if record is None:
            continue
        agreement = known_id_transfer_agreement(record, ship)
        if agreement is None:
            continue
        ship_class = _retirement_class(record, ship.hullid, catalog_hulls)
        if ship_class is None:
            continue
        retirable = retirable_record(ledger, record.record_id, ship_class, catalog_hulls)
        if retirable is None:
            # The record is active and the class is its own when known, so the
            # retirability rule admits it; a rejection means that rule changed.
            raise FleetLedgerInvariantError(
                f"active fleet record {record.record_id} of player {ledger.player_id} "
                f"was refused retirement as {ship_class}"
            )
        retire_record(
            ledger,
            retirable,
            FleetRetiredTraded(counterparty_player_id=ship.ownerid),
            turn=turn.settings.turn,
            evidence=FleetTradeSighting(
                ship_id=ship.id,
                hull_id=ship.hullid,
                built_turn_agreement=agreement,
            ),
        )


def _is_foreign_hulled_sighting(ship: Ship, player_id: int) -> bool:
    return (
        is_live_sighting(ship)
        and ship.hullid > 0
        and ship.ownerid > 0
        and ship.ownerid != player_id
    )


def _retirement_class(
    record: FleetShipRecord,
    observed_hull_id: int,
    hulls_by_id: dict[int, Hull],
) -> FleetShipClass | None:
    """The record's class, else the observed hull's (a transfer keeps the hull)."""
    record_class = record_ship_class(record, hulls_by_id)
    if record_class is not None:
        return record_class
    observed_hull = hulls_by_id.get(observed_hull_id)
    return hull_ship_class(observed_hull) if observed_hull is not None else None
