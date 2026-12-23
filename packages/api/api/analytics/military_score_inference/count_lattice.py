"""Departure pin for pinned vs uncharacterized departure.

Pure determination: does not admit SAT, persist, or retire fleet rows. Row count
facts (visible, hidden and arriving ships) are ``RowLattice``.
Contract: design-military-score-build-inference.md §3.12.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from api.analytics.fleet.field_constraints import (
    known_non_negative_component_id,
    known_positive_component_id,
    known_ship_id_value,
)
from api.analytics.fleet.ship_class import record_ship_class
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetShipClass,
    FleetShipRecord,
)
from api.analytics.military_score_inference.public_scoreboard_pairing import RowLattice
from api.models.components import Hull
from api.models.ship import Ship

DeparturePinKind = Literal["count_short", "fail", "exact_set", "spec_only"]


@dataclass(frozen=True)
class DeparturePin:
    kind: DeparturePinKind
    ship_class: FleetShipClass
    record_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClassRemainderSet:
    ship_class: FleetShipClass
    remainders: tuple[FleetShipRecord, ...]
    drop: int
    required_departures: int


def record_has_known_spec(record: FleetShipRecord) -> bool:
    """True when hull and mounts are FleetFieldKnown, not option-set unique-fill."""
    return _known_spec_key(record) is not None


def departure_pin(
    lattice: RowLattice,
    prior_ledger: FleetAcquisitionLedger | None,
    this_turn_ships: Sequence[Ship],
    *,
    hulls_by_id: dict[int, Hull],
) -> tuple[DeparturePin, ...]:
    """Pin remaining same-class rows after fleet-alibi cull, or say why not.

    One result per class with drop D > 0: count-short, fail, exact-set, or
    spec-only. Count-short means fewer records remain than ships that must have
    departed, whatever their specs. A same-class swap departs one warship that
    no column shows, so it can make the warship class count-short, but it is
    never pinned: the swapped-out ship is not identified. With no
    ``prior_ledger`` the fleet is unknown, and only a column drop can be
    count-short. Any other class with D <= 0 is omitted. Only exact-set names
    ``record_id``s. Unique-fill is not a pin.
    """
    remainder_sets = remainder_sets_after_alibi(
        lattice,
        prior_ledger,
        this_turn_ships,
        hulls_by_id=hulls_by_id,
    )
    pins = (_pin_class(remainder_set) for remainder_set in remainder_sets)
    return tuple(pin for pin in pins if pin is not None)


def _alibi_ship_ids(this_turn_ships: Sequence[Ship], player_id: int) -> frozenset[int]:
    return frozenset(
        ship.id for ship in this_turn_ships if ship.ownerid == player_id and ship.id > 0
    )


def unalibied_active_records(
    records: Iterable[FleetShipRecord],
    this_turn_ships: Sequence[Ship],
    player_id: int,
) -> tuple[FleetShipRecord, ...]:
    """Active records whose ship this turn does not show still owned by the player.

    A record with no known ship id cannot be alibied, so it stays.
    """
    alibi_ids = _alibi_ship_ids(this_turn_ships, player_id)
    return tuple(
        record
        for record in records
        if record.disposition == "active" and known_ship_id_value(record) not in alibi_ids
    )


def records_by_class(
    records: Iterable[FleetShipRecord],
    hulls_by_id: dict[int, Hull],
) -> dict[FleetShipClass, tuple[FleetShipRecord, ...]]:
    """Records of each class, with a key for both. A record of unknown class is in neither."""
    grouped: dict[FleetShipClass, list[FleetShipRecord]] = {"warship": [], "freighter": []}
    for record in records:
        ship_class = record_ship_class(record, hulls_by_id)
        if ship_class is not None:
            grouped[ship_class].append(record)
    return {ship_class: tuple(members) for ship_class, members in grouped.items()}


def remainder_sets_after_alibi(
    lattice: RowLattice,
    prior_ledger: FleetAcquisitionLedger | None,
    this_turn_ships: Sequence[Ship],
    *,
    hulls_by_id: dict[int, Hull],
) -> tuple[ClassRemainderSet, ...]:
    """Active prior rows still unalibied, grouped by class, with that class's departures.

    No ``prior_ledger`` means the fleet is unknown. A same-class swap then requires
    no departure, because nothing shows that no warship could have left.
    """
    if prior_ledger is None:
        unalibied_records = ()
        required_departures = lattice.column_drop
    else:
        unalibied_records = unalibied_active_records(
            prior_ledger.records, this_turn_ships, prior_ledger.player_id
        )
        required_departures = lattice.required_departures
    return tuple(
        ClassRemainderSet(
            ship_class=ship_class,
            remainders=remainders,
            drop=lattice.column_drop(ship_class),
            required_departures=required_departures(ship_class),
        )
        for ship_class, remainders in records_by_class(unalibied_records, hulls_by_id).items()
    )


def _pin_class(remainder_set: ClassRemainderSet) -> DeparturePin | None:
    drop = remainder_set.drop
    remainders = remainder_set.remainders
    ship_class = remainder_set.ship_class
    if len(remainders) < remainder_set.required_departures:
        return DeparturePin(kind="count_short", ship_class=ship_class)
    if drop <= 0:
        return None
    spec_keys = [_known_spec_key(record) for record in remainders]
    if any(spec_key is None for spec_key in spec_keys):
        return DeparturePin(kind="fail", ship_class=ship_class)
    if len(remainders) == drop:
        return DeparturePin(
            kind="exact_set",
            ship_class=ship_class,
            record_ids=tuple(record.record_id for record in remainders),
        )
    if len(set(spec_keys)) == 1:
        return DeparturePin(kind="spec_only", ship_class=ship_class)
    return DeparturePin(kind="fail", ship_class=ship_class)


def _known_spec_key(record: FleetShipRecord) -> tuple[int, int, int, int] | None:
    hull_id = known_positive_component_id(record.fields.hull)
    engine_id = known_positive_component_id(record.fields.engine)
    beam_id = known_non_negative_component_id(record.fields.beams)
    launcher_id = known_non_negative_component_id(record.fields.launchers)
    if hull_id is None or engine_id is None or beam_id is None or launcher_id is None:
        return None
    return hull_id, engine_id, beam_id, launcher_id
