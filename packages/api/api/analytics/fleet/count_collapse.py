"""Fleet count collapse: absorb surplus unobserved rows onto id-known survivors."""

from __future__ import annotations

import uuid

from api.analytics.fleet.field_constraints import (
    built_turn_upper_bound,
    known_ship_id_value,
    record_has_direct_observation,
    ship_id_matches_constraint,
)
from api.analytics.fleet.id_bound_ingest import claim_from_survivor, id_hold_admits
from api.analytics.fleet.scoreboard_departures import unretired_drops
from api.analytics.fleet.serialization import append_fleet_evidence_event
from api.analytics.fleet.ship_class import (
    record_ship_class,
    record_ship_class_from_known_hull,
    record_ship_class_from_scoreboard_delta,
)
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetEvidenceEvent,
    FleetFieldBounded,
    FleetFieldKnown,
    FleetFieldUnknown,
    FleetShipClass,
    FleetShipRecord,
)
from api.concepts.scoreboard_rows import current_turn_score_for_player
from api.concepts.ship_id_holds import ShipIdClaim
from api.models.components import Hull
from api.models.player import Score

COUNT_COLLAPSE_SOURCE = "fleet.count_collapse"

AbsorbableShipId = FleetFieldUnknown | FleetFieldBounded


def apply_fleet_count_collapse(
    ledger: FleetAcquisitionLedger,
    turn_context: FleetTurnContext,
) -> None:
    """Collapse surplus unobserved unknowns onto knowns per ship class. Mutates ledger.

    A class's cap is the scoreboard-implied count plus its unretired scoreboard
    departures, so a row that left on the board but is not yet retired is not
    merged into a survivor; only the surplus above that cap collapses.
    """
    turn = turn_context.turn
    holds = turn_context.ship_id_holds
    turn_number = turn.settings.turn
    hulls_by_id = {hull.id: hull for hull in turn.hulls}
    score = current_turn_score_for_player(turn, ledger.player_id)
    if score is None:
        return

    for ship_class in ("warship", "freighter"):
        cap = _implied_count(score, ship_class) + unretired_drops(ledger, ship_class)
        class_records = _active_records_for_class(ledger, ship_class, hulls_by_id)
        active_class = len(class_records)
        surplus = active_class - cap
        if surplus <= 0:
            continue

        absorbables: list[tuple[int, FleetShipRecord, AbsorbableShipId]] = []
        for index, record in enumerate(ledger.records):
            if record not in class_records:
                continue
            absorbable_ship_id = _absorbable_ship_id(record)
            if absorbable_ship_id is None:
                continue
            absorbables.append((index, record, absorbable_ship_id))
        absorbables.sort(key=lambda item: _absorbable_sort_key(item[2], item[1], item[0]))

        free_survivors: list[tuple[FleetShipRecord, ShipIdClaim]] = [
            (record, claim_from_survivor(record, turn_context, hulls_by_id))
            for record in class_records
            if _is_survivor(record, hulls_by_id)
        ]
        absorbable_index = 0
        while surplus > 0 and absorbable_index < len(absorbables):
            _, absorbable, absorbable_ship_id = absorbables[absorbable_index]
            absorbable_index += 1
            compatible = [
                (survivor, claim)
                for survivor, claim in free_survivors
                if _ship_id_admits_survivor(absorbable_ship_id, claim.ship_id)
                and id_hold_admits(absorbable, claim, holds)
            ]
            if not compatible:
                continue
            survivor, claim = min(compatible, key=lambda pair: pair[1].ship_id)
            candidate_set_size = len(compatible)
            surplus -= 1
            _collapse_one(
                absorbable,
                survivor,
                turn=turn_number,
                ship_class=ship_class,
                known_ship_id=claim.ship_id,
                candidate_set_size=candidate_set_size,
                remaining_surplus=surplus,
                absorbable_ship_id=absorbable_ship_id,
            )
            free_survivors = [pair for pair in free_survivors if pair[0] is not survivor]


def _implied_count(score: Score, ship_class: FleetShipClass) -> int:
    if ship_class == "warship":
        return score.capitalships
    return score.freighters


def _active_records_for_class(
    ledger: FleetAcquisitionLedger,
    ship_class: FleetShipClass,
    hulls_by_id: dict[int, Hull],
) -> list[FleetShipRecord]:
    # Active rows with no attributable ship class are excluded from per-class pools.
    records: list[FleetShipRecord] = []
    for record in ledger.records:
        if record.disposition != "active":
            continue
        record_class = record_ship_class(record, hulls_by_id)
        if record_class == ship_class:
            records.append(record)
    return records


def _absorbable_ship_id(record: FleetShipRecord) -> AbsorbableShipId | None:
    if record.disposition != "active":
        return None
    if record_has_direct_observation(record):
        return None
    ship_id = record.fields.ship_id
    if not isinstance(ship_id, (FleetFieldUnknown, FleetFieldBounded)):
        return None
    if record_ship_class_from_scoreboard_delta(record) is None:
        return None
    return ship_id


def _is_survivor(record: FleetShipRecord, hulls_by_id: dict[int, Hull]) -> bool:
    if record.disposition != "active":
        return False
    if _known_ship_id(record) is None:
        return False
    return record_ship_class_from_known_hull(record, hulls_by_id) is not None


def _known_ship_id(record: FleetShipRecord) -> int | None:
    return known_ship_id_value(record)


def _ship_id_admits_survivor(constraint: AbsorbableShipId, ship_id: int) -> bool:
    """Collapse-local admit: Unknown matches any survivor id; else shared constraint match.

    Keep Unknown universal-admit here only. Shared ``ship_id_matches_constraint`` is
    used by observation matching and must not treat Unknown as a match for every id.
    """
    if isinstance(constraint, FleetFieldUnknown):
        return True
    return ship_id_matches_constraint(constraint, ship_id)


def _absorbable_sort_key(
    ship_id: AbsorbableShipId,
    record: FleetShipRecord,
    ledger_index: int,
) -> tuple[object, ...]:
    built_turn = built_turn_upper_bound(record)
    built_turn_key = built_turn if built_turn is not None else float("inf")
    return (
        _constraint_tightness_key(ship_id),
        built_turn_key,
        ledger_index,
    )


def _constraint_tightness_key(constraint: AbsorbableShipId) -> tuple[int, int | float]:
    """Sort key for absorbable shipId: eq, then numeric bounds, then fully unknown."""
    if isinstance(constraint, FleetFieldBounded):
        bound = constraint.value
        if not isinstance(bound, (int, float)):
            return (5, 0)
        if constraint.operator == "eq":
            return (0, 0)
        if constraint.operator in ("lte", "lt"):
            return (2, bound)
        if constraint.operator in ("gte", "gt"):
            return (3, -bound)
        return (5, 0)
    return (4, 0)


def _constraint_tightness_label(constraint: AbsorbableShipId) -> str:
    if isinstance(constraint, FleetFieldBounded):
        return f"{constraint.operator}:{constraint.value}"
    return "unknown"


def _collapse_one(
    absorbable: FleetShipRecord,
    survivor: FleetShipRecord,
    *,
    turn: int,
    ship_class: FleetShipClass,
    known_ship_id: int,
    candidate_set_size: int,
    remaining_surplus: int,
    absorbable_ship_id: AbsorbableShipId,
) -> None:
    constraint_tightness = _constraint_tightness_label(absorbable_ship_id)

    if isinstance(survivor.fields.built_turn, FleetFieldUnknown) and not isinstance(
        absorbable.fields.built_turn, FleetFieldUnknown
    ):
        survivor.fields.built_turn = absorbable.fields.built_turn
    if not survivor.build_option_sets and absorbable.build_option_sets:
        survivor.build_option_sets = list(absorbable.build_option_sets)
        survivor.display_default_option_set_index = absorbable.display_default_option_set_index

    absorbable.fields.ship_id = FleetFieldKnown(known_ship_id)
    absorbable.disposition = "merged"

    payload: dict[str, object] = {
        "peerRecordId": survivor.record_id,
        "shipId": known_ship_id,
        "shipClass": ship_class,
        "constraintTightness": constraint_tightness,
        "tieBreak": "ship_id",
        "candidateSetSize": candidate_set_size,
        "remainingSurplus": remaining_surplus,
    }
    append_fleet_evidence_event(
        absorbable,
        _new_count_collapse_event(turn=turn, payload=payload),
    )
    survivor_payload = {
        **payload,
        "peerRecordId": absorbable.record_id,
    }
    append_fleet_evidence_event(
        survivor,
        _new_count_collapse_event(turn=turn, payload=survivor_payload),
    )


def _new_count_collapse_event(
    *,
    turn: int,
    payload: dict[str, object],
) -> FleetEvidenceEvent:
    return FleetEvidenceEvent(
        event_id=str(uuid.uuid4()),
        kind="count_collapse",
        turn=turn,
        source=COUNT_COLLAPSE_SOURCE,
        payload=payload,
    )
