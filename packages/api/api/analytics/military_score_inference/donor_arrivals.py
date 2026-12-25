"""The ships a donor may have given, from its prior-turn fleet records.

A ship that arrives was on the donor's prior-turn ledger: a gift resolves before
building, and so does a forced surrender. A capture is almost always on it too. A
ship built and captured in the same host run is not, nor is one passed on twice in
that run.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from api.analytics.fleet.field_constraints import known_ship_id_value
from api.analytics.fleet.known_ship_identity import foreign_transfer_agreement
from api.analytics.fleet.types import FleetShipRecord
from api.analytics.military_score_inference.count_lattice import (
    records_by_class,
    unalibied_active_records,
)
from api.concepts.ship_id_holds import is_live_sighting
from api.models.components import Hull
from api.models.ship import Ship


def donor_warship_candidates(
    donor_records: Iterable[FleetShipRecord],
    this_turn_ships: Sequence[Ship],
    *,
    donor_player_id: int,
    receiver_player_id: int,
    hulls_by_id: dict[int, Hull],
) -> tuple[FleetShipRecord, ...]:
    """The donor's active warships that may have gone to the receiver this turn.

    ``donor_records`` are the donor's records at the end of the prior turn. A ship
    that this turn shows still with the donor, or with a third player, is left out.
    A record of unknown class is not a candidate.
    """
    third_party_ships = {
        ship.id: ship
        for ship in this_turn_ships
        if is_live_sighting(ship) and ship.ownerid not in (donor_player_id, receiver_player_id)
    }

    def went_to_third_party(record: FleetShipRecord) -> bool:
        ship = third_party_ships.get(known_ship_id_value(record))
        return (
            ship is not None
            and foreign_transfer_agreement(record, ship, donor_player_id) is not None
        )

    unalibied = unalibied_active_records(donor_records, this_turn_ships, donor_player_id)
    return tuple(
        record
        for record in records_by_class(unalibied, hulls_by_id)["warship"]
        if not went_to_third_party(record)
    )
