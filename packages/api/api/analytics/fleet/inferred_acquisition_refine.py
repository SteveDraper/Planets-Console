"""Refine inferred fleet acquisition rows from held solutions and persist placeholders."""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from api.analytics.fleet.display_default_option_set import (
    display_default_option_set_index,
)
from api.analytics.fleet.field_constraints import (
    known_built_turn_value,
    record_has_direct_observation,
)
from api.analytics.fleet.held_solutions import FleetInferenceMaterialization
from api.analytics.fleet.inferred_acquisition_ingest import (
    _ledger_has_placeholders_for_turn,
    _placeholder_rows_for_built_turn,
    _placeholder_rows_for_turn,
)
from api.analytics.fleet.observation_ingest import observation_established_full_fit
from api.analytics.fleet.observation_option_locks import (
    LockFilterEmptyPolicy,
    observation_locks_from_record,
    resolve_option_sets_respecting_locks,
)
from api.analytics.fleet.pinned_departure_retire import retire_exact_set_pinned_departures
from api.analytics.fleet.serialization import append_fleet_evidence_event
from api.analytics.fleet.solution_option_sets import RankedShipBuilds, option_sets_by_slot
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetBuildOptionSet,
    FleetEvidenceEvent,
    FleetFieldKnown,
    FleetFieldUnknown,
    FleetShipClass,
    FleetShipRecord,
    FleetTurnSnapshot,
)
from api.analytics.military_score_inference.inference_api_payload import (
    inference_solution_ship_build_from_wire,
    inference_wire_ship_build_entries,
    inference_wire_solution_objective_value,
)
from api.analytics.military_score_inference.post_unsat_placeholders import (
    UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID,
    explode_placeholder_to_unit_payloads,
)
from api.analytics.military_score_inference.ship_build_combos import (
    GENERIC_ZERO_MILITARY_SCORE_LABEL,
    is_generic_zero_military_score_combo_id,
)
from api.concepts.hulls import (
    GENERIC_FREIGHTER_SENTINEL_HULL_ID,
    UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID,
    is_generic_freighter_sentinel_hull_id,
    is_unknown_military_ship_sentinel_hull_id,
)
from api.models.game import TurnInfo

UNKNOWN_MILITARY_SHIP_LABEL = "Unknown military ship"

INFERENCE_SOURCE = "scores.inference"


def refine_inferred_acquisitions_from_scores(
    snapshot: FleetTurnSnapshot,
    turn: TurnInfo,
    *,
    inference_materialization: FleetInferenceMaterialization,
) -> FleetTurnSnapshot:
    """Apply held scores: retire exact-set pins, then refine placeholder option sets."""
    for ledger in snapshot.players:
        refine_player_inferred_acquisitions_from_scores(
            ledger,
            turn,
            game_id=snapshot.game_id,
            perspective=snapshot.perspective,
            inference_materialization=inference_materialization,
        )
    return snapshot


def refine_player_inferred_acquisitions_from_scores(
    ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    game_id: int,
    perspective: int,
    inference_materialization: FleetInferenceMaterialization,
) -> None:
    """Apply held scores: retire exact-set pins, then refine placeholder option sets."""
    turn_number = turn.settings.turn
    inference = inference_materialization.inference
    load_turn = inference_materialization.load_turn
    held = inference.held_inference_for_scoreboard_turn(
        game_id=game_id,
        perspective=perspective,
        scoreboard_turn=turn_number,
        player_id=ledger.player_id,
        turn=turn,
        load_turn=load_turn,
    )
    retire_exact_set_pinned_departures(
        ledger,
        turn_number=turn_number,
        pins=held.departure_pins,
    )
    if not _ledger_has_placeholders_for_turn(ledger, turn_number):
        return
    for built_turn in _distinct_placeholder_built_turns(ledger, turn_number):
        held = inference.held_inference_for_placeholder(
            game_id=game_id,
            perspective=perspective,
            shell_turn=turn_number,
            built_turn=built_turn,
            player_id=ledger.player_id,
            turn=turn,
            load_turn=load_turn,
        )
        if not held.solutions and not held.placeholders:
            continue
        _refine_player_placeholders_for_built_turn(
            ledger,
            shell_turn=turn_number,
            built_turn=built_turn,
            solutions=list(held.solutions),
            persist_placeholders=list(held.placeholders),
            search_status=held.search_status,
        )


def _distinct_placeholder_built_turns(
    ledger: FleetAcquisitionLedger,
    shell_turn: int,
) -> tuple[int, ...]:
    built_turns: set[int] = set()
    for ship_class in ("warship", "freighter"):
        for record in _placeholder_rows_for_turn(ledger, shell_turn, ship_class=ship_class):
            built_turn = known_built_turn_value(record)
            if built_turn is not None:
                built_turns.add(built_turn)
    return tuple(sorted(built_turns))


def _refine_player_placeholders_for_built_turn(
    ledger: FleetAcquisitionLedger,
    *,
    shell_turn: int,
    built_turn: int,
    solutions: list[dict[str, object]],
    persist_placeholders: list[dict[str, object]],
    search_status: str,
) -> None:
    ranked_ship_builds = [_ranked_ship_builds_from_wire(solution) for solution in solutions]
    for ship_class in ("warship", "freighter"):
        rows = _placeholder_rows_for_built_turn(
            ledger,
            shell_turn=shell_turn,
            built_turn=built_turn,
            ship_class=ship_class,
        )
        if ranked_ship_builds:
            option_sets_by_row = option_sets_by_slot(
                ranked_ship_builds,
                ship_class=ship_class,
                slot_count=len(rows),
            )
        else:
            option_sets_by_row = _option_sets_by_persist_unit(
                persist_placeholders,
                ship_class=ship_class,
                slot_count=len(rows),
            )
        _assign_option_sets_to_placeholders(
            rows,
            option_sets_by_row,
            shell_turn=shell_turn,
            search_status=search_status,
            built_turn=built_turn,
        )


def _ranked_ship_builds_from_wire(solution: dict[str, object]) -> RankedShipBuilds:
    """Decode one held solution, skipping ship build entries that do not decode."""
    decoded = map(
        inference_solution_ship_build_from_wire,
        inference_wire_ship_build_entries(solution),
    )
    return RankedShipBuilds(
        rank_weight=inference_wire_solution_objective_value(solution),
        ship_builds=tuple(ship_build for ship_build in decoded if ship_build is not None),
    )


def _option_sets_by_persist_unit(
    persist_placeholders: list[dict[str, object]],
    *,
    ship_class: FleetShipClass,
    slot_count: int,
) -> list[tuple[FleetBuildOptionSet, ...]]:
    """Explode persist placeholders of one class into one single-item tuple per unit.

    Every slot is empty when the exploded unit count differs from ``slot_count``:
    units are never padded, truncated, or merged to fit the scoreboard-seeded rows.
    """
    units: list[dict[str, object]] = []
    for placeholder in persist_placeholders:
        if _placeholder_ship_class(placeholder) == ship_class:
            units.extend(explode_placeholder_to_unit_payloads(placeholder))
    if len(units) != slot_count:
        return [()] * slot_count
    return [(_option_set_from_placeholder_unit(unit),) for unit in units]


def _placeholder_ship_class(placeholder: Mapping[str, object]) -> FleetShipClass | None:
    hull_id = placeholder.get("hullId")
    if isinstance(hull_id, int) and not isinstance(hull_id, bool):
        if is_unknown_military_ship_sentinel_hull_id(hull_id):
            return "warship"
        if is_generic_freighter_sentinel_hull_id(hull_id):
            return "freighter"
    combo_id = placeholder.get("id")
    if isinstance(combo_id, str):
        if combo_id == UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID:
            return "warship"
        if is_generic_zero_military_score_combo_id(combo_id):
            return "freighter"
    return None


def _wire_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _option_set_from_placeholder_unit(unit: Mapping[str, object]) -> FleetBuildOptionSet:
    """Map one exploded persist unit onto a hull-sentinel option set.

    Copies hull sentinel and per-unit envelope. Does not invent engine, beam,
    or torp fills.
    """
    combo_id = unit.get("id")
    if not isinstance(combo_id, str) or not combo_id:
        combo_id = None
    hull_id = _wire_int(unit.get("hullId"))
    if hull_id is None:
        if combo_id == UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID:
            hull_id = UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID
        elif combo_id is not None and is_generic_zero_military_score_combo_id(combo_id):
            hull_id = GENERIC_FREIGHTER_SENTINEL_HULL_ID
    label = ""
    if combo_id == UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID:
        label = UNKNOWN_MILITARY_SHIP_LABEL
    elif combo_id is not None and is_generic_zero_military_score_combo_id(combo_id):
        label = GENERIC_ZERO_MILITARY_SCORE_LABEL
    return FleetBuildOptionSet(
        combo_id=combo_id,
        label=label,
        hull_id=hull_id,
        military_score_delta_2x_min=_wire_int(unit.get("militaryScoreDelta2xMin")),
        military_score_delta_2x_max=_wire_int(unit.get("militaryScoreDelta2xMax")),
    )


def _assign_option_sets_to_placeholders(
    placeholders: list[FleetShipRecord],
    option_sets_by_row: list[tuple[FleetBuildOptionSet, ...]],
    *,
    shell_turn: int,
    search_status: str,
    built_turn: int,
) -> None:
    for record, option_sets in zip(placeholders, option_sets_by_row, strict=True):
        # Full-information observation already locked a confirmed fit; do not
        # replace it with inferred alternates (phase-2 refine after sighting).
        if observation_established_full_fit(record):
            continue
        if not option_sets:
            continue
        if record_has_direct_observation(record):
            resolved = resolve_option_sets_respecting_locks(
                option_sets,
                observation_locks_from_record(record),
                on_empty=LockFilterEmptyPolicy.KEEP_PRIOR,
            )
            # Foreign-hull (or otherwise incompatible) inference candidates were
            # all dropped. KEEP_PRIOR leaves observation's prior sets (often a
            # hull-only seed) rather than wiping to [].
            if resolved is None:
                continue
            option_sets = resolved
        prior_sets = tuple(record.build_option_sets)
        if prior_sets == option_sets:
            continue
        record.build_option_sets = list(option_sets)
        record.display_default_option_set_index = display_default_option_set_index(option_sets)
        _ensure_unknown_spec_fields(record)
        append_fleet_evidence_event(
            record,
            _inference_update_event(
                turn=shell_turn,
                search_status=search_status,
                option_set_count=len(option_sets),
                built_turn=built_turn,
            ),
        )


def _ensure_unknown_spec_fields(record: FleetShipRecord) -> None:
    """Clear component fields so display comes from build option sets.

    Do not touch ``ship_id``: option sets never carry host ids, and scoreboard
    ``lte`` bounds / known sightings must survive refine (including persist
    phase-2 refine after observation ingest already tightened bounds).
    """
    if not isinstance(record.fields.hull, FleetFieldKnown):
        record.fields.hull = FleetFieldUnknown()
    if not isinstance(record.fields.engine, FleetFieldKnown):
        record.fields.engine = FleetFieldUnknown()
    if not isinstance(record.fields.beams, FleetFieldKnown):
        record.fields.beams = FleetFieldUnknown()
    if not isinstance(record.fields.launchers, FleetFieldKnown):
        record.fields.launchers = FleetFieldUnknown()
    if not isinstance(record.fields.location, FleetFieldKnown):
        record.fields.location = FleetFieldUnknown()


def _inference_update_event(
    *,
    turn: int,
    search_status: str,
    option_set_count: int,
    built_turn: int,
) -> FleetEvidenceEvent:
    payload: dict[str, object] = {
        "searchStatus": search_status,
        "optionSetCount": option_set_count,
    }
    if built_turn < turn:
        payload["segmentHostTurn"] = built_turn
        payload["acceleratedIngest"] = True
    return FleetEvidenceEvent(
        event_id=str(uuid.uuid4()),
        kind="inference_update",
        turn=turn,
        source=INFERENCE_SOURCE,
        payload=payload,
    )
