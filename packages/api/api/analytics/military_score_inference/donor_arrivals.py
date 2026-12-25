"""The ships a donor may have given, from its prior-turn fleet records.

A ship that arrives was on the donor's prior-turn ledger: a gift resolves before
building, and so does a forced surrender. A capture is almost always on it too. A
ship built and captured in the same host run is not, nor is one passed on twice in
that run.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from api.analytics.fleet.field_constraints import known_ship_id_value
from api.analytics.fleet.known_ship_identity import foreign_transfer_agreement
from api.analytics.fleet.ship_class import record_ship_class
from api.analytics.fleet.types import CounterpartyFleet, FleetShipRecord
from api.analytics.military_score_inference.count_lattice import (
    records_by_class,
    unalibied_active_records,
)
from api.analytics.military_score_inference.fleet_record_pricing import (
    record_military_values_2x,
)
from api.analytics.military_score_inference.recorded_arrivals import (
    DonorRecordValues,
    RecordedArrivals,
)
from api.concepts.ship_id_holds import is_live_sighting
from api.models.components import Beam, Engine, Hull, Torpedo
from api.models.ship import Ship

DonorLedgerStatus = Literal[
    "recorded", "partial", "unpriced", "no_warships", "missing", "not_final"
]


@dataclass(frozen=True, slots=True)
class DonorLedgerCoverage:
    """How much of one donor's prior-turn ledger could be priced for an arrival.

    ``missing`` and ``not_final`` describe a ledger that was not used; a row that has no
    way to read ledgers is ``missing`` too. A usable ledger is ``recorded`` when every
    candidate ship has a price, ``partial`` when some have one, ``unpriced`` when none
    does and ``no_warships`` when it leaves no candidate. The status does not say
    whether the row offers the donor's recorded values: a row that cannot afford them
    offers none.

    ``unpriced_warships`` counts candidate warships without a price and candidate ships
    of unknown class. ``inferred_warships`` counts ships priced from inferred option
    sets, which can lack the true build.
    """

    player_id: int
    status: DonorLedgerStatus
    unpriced_warships: int
    inferred_warships: int


@dataclass(frozen=True, slots=True)
class DonorLedgerReading:
    """The priced ships one donor may have given, None when there are none, and their coverage."""

    recorded_arrivals: RecordedArrivals | None
    coverage: DonorLedgerCoverage


def read_donor_ledger(
    fleet: CounterpartyFleet,
    this_turn_ships: Sequence[Ship],
    *,
    donor_player_id: int,
    receiver_player_id: int,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> DonorLedgerReading:
    """Price the warships of the donor's prior-turn ``fleet`` that may have arrived.

    A ship without a price adds no value and does not keep the others from being used.
    """
    if fleet.status != "final":
        return DonorLedgerReading(
            recorded_arrivals=None,
            coverage=DonorLedgerCoverage(
                player_id=donor_player_id,
                status=fleet.status,
                unpriced_warships=0,
                inferred_warships=0,
            ),
        )
    values_by_record_id = {
        record.record_id: record_military_values_2x(
            record,
            hulls_by_id=hulls_by_id,
            engines_by_id=engines_by_id,
            beams_by_id=beams_by_id,
            torpedos_by_id=torpedos_by_id,
        )
        for record in donor_warship_candidates(
            fleet.active_records,
            this_turn_ships,
            donor_player_id=donor_player_id,
            receiver_player_id=receiver_player_id,
            hulls_by_id=hulls_by_id,
        )
    }
    priced = {
        record_id: values for record_id, values in values_by_record_id.items() if values is not None
    }
    of_unknown_class = sum(
        record_ship_class(record, hulls_by_id) is None
        for record in _records_that_may_have_left(
            fleet.active_records,
            this_turn_ships,
            donor_player_id=donor_player_id,
            receiver_player_id=receiver_player_id,
        )
    )
    unpriced_warships = len(values_by_record_id) - len(priced) + of_unknown_class
    return DonorLedgerReading(
        recorded_arrivals=(
            RecordedArrivals(
                records=tuple(
                    DonorRecordValues(record_id=record_id, values_2x=values.values_2x)
                    for record_id, values in priced.items()
                )
            )
            if priced
            else None
        ),
        coverage=DonorLedgerCoverage(
            player_id=donor_player_id,
            status=_final_ledger_status(len(priced), unpriced_warships),
            unpriced_warships=unpriced_warships,
            inferred_warships=sum(values.is_inferred for values in priced.values()),
        ),
    )


def _final_ledger_status(priced_warships: int, unpriced_warships: int) -> DonorLedgerStatus:
    if priced_warships:
        return "partial" if unpriced_warships else "recorded"
    return "unpriced" if unpriced_warships else "no_warships"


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
    may_have_left = _records_that_may_have_left(
        donor_records,
        this_turn_ships,
        donor_player_id=donor_player_id,
        receiver_player_id=receiver_player_id,
    )
    return records_by_class(may_have_left, hulls_by_id)["warship"]


def _records_that_may_have_left(
    donor_records: Iterable[FleetShipRecord],
    this_turn_ships: Sequence[Ship],
    *,
    donor_player_id: int,
    receiver_player_id: int,
) -> tuple[FleetShipRecord, ...]:
    """Active records of any class, less those this turn shows with the donor or a third player."""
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

    return tuple(
        record
        for record in unalibied_active_records(donor_records, this_turn_ships, donor_player_id)
        if not went_to_third_party(record)
    )
