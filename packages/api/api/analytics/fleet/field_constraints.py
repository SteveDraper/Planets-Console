"""Shared helpers for fleet field constraint and record predicates."""

from __future__ import annotations

from collections.abc import Iterable

from api.analytics.fleet.types import (
    BuiltTurnAgreement,
    FleetFieldBounded,
    FleetFieldConstraint,
    FleetFieldKnown,
    FleetFieldOptions,
    FleetShipRecord,
)
from api.concepts.accelerated_scoreboard import AppearanceTurns

_DIRECT_OBSERVATION_EVENT_KINDS = frozenset({"sighting", "position_update"})


def known_positive_component_id(field: FleetFieldConstraint) -> int | None:
    if not isinstance(field, FleetFieldKnown):
        return None
    value = field.value
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return None
    return value


def known_non_negative_component_id(field: FleetFieldConstraint) -> int | None:
    """Known integer component id, including confirmed-empty ``0`` mounts."""
    if not isinstance(field, FleetFieldKnown):
        return None
    value = field.value
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return None
    return value


def known_built_turn_value(record: FleetShipRecord) -> int | None:
    built_turn = record.fields.built_turn
    if isinstance(built_turn, FleetFieldKnown) and isinstance(built_turn.value, int):
        return built_turn.value
    return None


def built_turn_upper_bound(record: FleetShipRecord) -> int | None:
    """The turn by which the ship certainly existed: its known ``builtTurn`` or latest option."""
    built_turn = record.fields.built_turn
    if isinstance(built_turn, FleetFieldOptions):
        return max((value for value in built_turn.values if isinstance(value, int)), default=None)
    return known_built_turn_value(record)


def built_turn_agreement(record: FleetShipRecord, built_turn: int | None) -> BuiltTurnAgreement:
    """How the record's ``builtTurn`` constraint compares with an observed built turn.

    No observed built turn, or a record constraint that names no turn, is ``unknown``.
    A known value agrees when equal and an option set when it contains the turn;
    otherwise they disagree.
    """
    if built_turn is None:
        return "unknown"
    constraint = record.fields.built_turn
    if isinstance(constraint, FleetFieldKnown):
        return "agrees" if constraint.value == built_turn else "disagrees"
    if isinstance(constraint, FleetFieldOptions):
        return "agrees" if built_turn in constraint.values else "disagrees"
    return "unknown"


def built_turn_constraint(appearance: AppearanceTurns) -> FleetFieldKnown | FleetFieldOptions:
    """``builtTurn`` for a first-appearance range: known for one turn, else each turn as options."""
    if appearance.first == appearance.last:
        return FleetFieldKnown(appearance.first)
    return FleetFieldOptions(values=tuple(range(appearance.first, appearance.last + 1)))


def known_ship_built_turns(records: Iterable[FleetShipRecord]) -> dict[int, int]:
    """Known positive ``ship_id -> built_turn`` pairs, skipping ``merged`` identity duplicates."""
    built_turns: dict[int, int] = {}
    for record in records:
        if record.disposition == "merged":
            continue
        ship_id = known_positive_component_id(record.fields.ship_id)
        built_turn = known_built_turn_value(record)
        if ship_id is not None and built_turn is not None:
            built_turns[ship_id] = built_turn
    return built_turns


def known_ship_id_value(record: FleetShipRecord) -> int | None:
    """Concrete host ship id when the record field is a known integer (not bool)."""
    ship_id = record.fields.ship_id
    if not isinstance(ship_id, FleetFieldKnown):
        return None
    value = ship_id.value
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value


def record_has_direct_observation(record: FleetShipRecord) -> bool:
    """True when the record carries a turnInfo.ships sighting or position update."""
    return any(event.kind in _DIRECT_OBSERVATION_EVENT_KINDS for event in record.events)


def ship_id_matches_constraint(constraint: FleetFieldConstraint, ship_id: int) -> bool:
    """True when a concrete ship id satisfies a Known or Bounded ship_id constraint.

    ``FleetFieldUnknown`` never matches here. Callers that need Unknown as a
    universal admit (count collapse absorb pairing) must handle that locally.
    """
    if isinstance(constraint, FleetFieldKnown):
        return constraint.value == ship_id
    if isinstance(constraint, FleetFieldBounded):
        bound = constraint.value
        if not isinstance(bound, (int, float)):
            return False
        if constraint.operator == "lte":
            return ship_id <= bound
        if constraint.operator == "lt":
            return ship_id < bound
        if constraint.operator == "gte":
            return ship_id >= bound
        if constraint.operator == "gt":
            return ship_id > bound
        if constraint.operator == "eq":
            return ship_id == bound
    return False
