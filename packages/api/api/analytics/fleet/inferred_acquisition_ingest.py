"""Ingest inferred fleet acquisitions from scoreboard deltas and scores held solutions."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from api.analytics.fleet.field_constraints import built_turn_constraint, known_built_turn_value
from api.analytics.fleet.scoreboard_placeholder_targets import (
    ScoreboardPlaceholderTarget,
    scoreboard_placeholder_targets,
)
from api.analytics.fleet.serialization import append_fleet_evidence_event
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetBuildOptionSet,
    FleetEvidenceEvent,
    FleetFieldKnown,
    FleetShipClass,
    FleetShipRecord,
    FleetShipRecordFields,
    FleetTurnSnapshot,
)
from api.concepts.accelerated_scoreboard import (
    HOMEBASE_STARTING_FREIGHTER_ENGINE_ID,
    HOMEBASE_STARTING_FREIGHTER_HULL_ID,
    HomeworldSeedCounts,
    homeworld_seed_counts,
)
from api.concepts.scoreboard_rows import current_turn_score_for_player
from api.exceptions import CoreAPIError
from api.models.game import TurnInfo

if TYPE_CHECKING:
    # Runtime import would load the scores transport stack into the compute leg.
    from api.analytics.fleet.held_solutions import FleetInferenceMaterialization

SCOREBOARD_SOURCE = "scoreboard"


class MalformedScoreboardAcquisitionError(CoreAPIError):
    """A ``scoreboard_delta`` event payload does not match what its writer stores."""


@dataclass(frozen=True)
class StartingInventoryAcquisition:
    """A homeworld starting ship seeded on a scoreboard seed turn."""

    ship_class: FleetShipClass


@dataclass(frozen=True)
class BuildPlaceholderAcquisition:
    """A ship a scoreboard build delta reports, held as a placeholder until observed."""

    ship_class: FleetShipClass
    segment_scoreboard_turn: int


ScoreboardAcquisition = StartingInventoryAcquisition | BuildPlaceholderAcquisition


def ingest_turn_inferred_acquisitions(
    snapshot: FleetTurnSnapshot,
    turn: TurnInfo,
    *,
    inference_materialization: FleetInferenceMaterialization | None = None,
) -> FleetTurnSnapshot:
    """Create scoreboard placeholders and optionally refine them from held solutions."""
    for ledger in snapshot.players:
        ingest_player_inferred_acquisitions(
            ledger,
            turn,
            game_id=snapshot.game_id,
            perspective=snapshot.perspective,
            inference_materialization=inference_materialization,
        )
    return snapshot


def ingest_player_inferred_acquisitions(
    ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    game_id: int,
    perspective: int,
    inference_materialization: FleetInferenceMaterialization | None = None,
) -> None:
    """Create scoreboard placeholders and optionally refine them for one player ledger."""
    turn_number = turn.settings.turn
    score = current_turn_score_for_player(turn, ledger.player_id)
    if score is not None:
        seed = homeworld_seed_counts(score, turn)
        if seed is not None:
            _ensure_homeworld_starting_inventory_rows(
                ledger,
                shell_turn=turn_number,
                seed=seed,
            )
        targets = scoreboard_placeholder_targets(score, turn)
        if targets is not None:
            for target in targets:
                _ensure_placeholder_target_rows(
                    ledger,
                    target=target,
                    shell_turn=turn_number,
                )

    if inference_materialization is not None:
        from api.analytics.fleet.inferred_acquisition_refine import (
            refine_player_inferred_acquisitions_from_scores,
        )

        refine_player_inferred_acquisitions_from_scores(
            ledger,
            turn,
            game_id=game_id,
            perspective=perspective,
            inference_materialization=inference_materialization,
        )


def _ensure_homeworld_starting_inventory_rows(
    ledger: FleetAcquisitionLedger,
    *,
    shell_turn: int,
    seed: HomeworldSeedCounts,
) -> None:
    """Seed homeworld starting ships the build deltas on this shell turn omit."""
    _ensure_starting_inventory_rows(
        ledger,
        shell_turn=shell_turn,
        ship_class="freighter",
        expected_count=seed.freighters,
        count_starter_sighting=seed.sighting_fills_starting_freighter,
    )
    _ensure_starting_inventory_rows(
        ledger,
        shell_turn=shell_turn,
        ship_class="warship",
        expected_count=seed.warships,
        count_starter_sighting=seed.sighting_fills_starting_freighter,
    )


def _ensure_starting_inventory_rows(
    ledger: FleetAcquisitionLedger,
    *,
    shell_turn: int,
    ship_class: FleetShipClass,
    expected_count: int,
    count_starter_sighting: bool,
) -> None:
    if expected_count <= 0:
        return
    existing_count = sum(
        1
        for record in ledger.records
        if _fills_starting_inventory_slot(
            record,
            shell_turn=shell_turn,
            ship_class=ship_class,
            count_starter_sighting=count_starter_sighting,
        )
    )
    for _ in range(expected_count - existing_count):
        fields, option_sets = _starting_inventory_fields_and_option_sets(ship_class)
        record = FleetShipRecord(
            record_id=str(uuid.uuid4()),
            fields=fields,
            build_option_sets=option_sets,
            display_default_option_set_index=0,
        )
        append_fleet_evidence_event(
            record,
            _homeworld_starting_inventory_event(
                turn=shell_turn,
                ship_class=ship_class,
            ),
        )
        ledger.records.append(record)


def _fills_starting_inventory_slot(
    record: FleetShipRecord,
    *,
    shell_turn: int,
    ship_class: FleetShipClass,
    count_starter_sighting: bool,
) -> bool:
    """Active row that already accounts for one homeworld starting ship of this class.

    A seed tagged on this shell turn counts. When ``count_starter_sighting`` is
    set, an active built-turn-1 starting-freighter hull also fills the freighter
    slot. ``HomeworldSeedCounts`` sets that flag on the non-accelerated opening
    reveal and on a late joiner's first row (``JOINED``).
    """
    if record.disposition != "active":
        return False
    if scoreboard_acquisition(record, shell_turn) == StartingInventoryAcquisition(ship_class):
        return True
    return (
        count_starter_sighting
        and ship_class == "freighter"
        and known_built_turn_value(record) == 1
        and record.fields.hull == FleetFieldKnown(HOMEBASE_STARTING_FREIGHTER_HULL_ID)
    )


def _starting_inventory_fields_and_option_sets(
    ship_class: FleetShipClass,
) -> tuple[FleetShipRecordFields, list[FleetBuildOptionSet]]:
    """Field constraints and option sets for homeworld starting inventory rows.

    Freighters are known MDSF + Transwarp (Nu starter fit) so observation match
    can use a standard lock-compatible option set rather than an empty pool.
    """
    if ship_class == "freighter":
        hull_id = HOMEBASE_STARTING_FREIGHTER_HULL_ID
        engine_id = HOMEBASE_STARTING_FREIGHTER_ENGINE_ID
        return (
            FleetShipRecordFields(
                built_turn=FleetFieldKnown(1),
                hull=FleetFieldKnown(hull_id),
                engine=FleetFieldKnown(engine_id),
            ),
            [
                FleetBuildOptionSet(
                    hull_id=hull_id,
                    engine_id=engine_id,
                    beam_count=0,
                    launcher_count=0,
                )
            ],
        )
    return (
        FleetShipRecordFields(built_turn=FleetFieldKnown(1)),
        [],
    )


def _homeworld_starting_inventory_event(
    *,
    turn: int,
    ship_class: FleetShipClass,
) -> FleetEvidenceEvent:
    return FleetEvidenceEvent(
        event_id=str(uuid.uuid4()),
        kind="scoreboard_delta",
        turn=turn,
        source=SCOREBOARD_SOURCE,
        payload={
            "shipClass": ship_class,
            "warshipDelta": 0,
            "freighterDelta": 0,
            "homeworldStartingInventory": True,
        },
    )


def _ensure_placeholder_target_rows(
    ledger: FleetAcquisitionLedger,
    *,
    target: ScoreboardPlaceholderTarget,
    shell_turn: int,
) -> None:
    builds_by_class: tuple[tuple[FleetShipClass, int], ...] = (
        ("warship", target.warship_delta),
        ("freighter", target.freighter_delta),
    )
    for ship_class, build_count in builds_by_class:
        existing = placeholder_rows_for_segment(
            ledger,
            shell_turn,
            segment_scoreboard_turn=target.segment_scoreboard_turn,
            ship_class=ship_class,
        )
        for _ in range(build_count - len(existing)):
            record = FleetShipRecord(
                record_id=str(uuid.uuid4()),
                fields=FleetShipRecordFields(
                    built_turn=built_turn_constraint(target.first_appearance),
                ),
            )
            append_fleet_evidence_event(
                record,
                _scoreboard_delta_event(
                    turn=shell_turn,
                    ship_class=ship_class,
                    build_count=build_count,
                    segment_scoreboard_turn=target.segment_scoreboard_turn,
                ),
            )
            ledger.records.append(record)


def placeholder_segment_scoreboard_turns(
    ledger: FleetAcquisitionLedger,
    shell_turn: int,
) -> tuple[int, ...]:
    """Sorted segment scoreboard turns of this shell turn's active build placeholders."""
    return tuple(
        sorted(
            {
                acquisition.segment_scoreboard_turn
                for _, acquisition in _active_build_placeholders(ledger, shell_turn)
            }
        )
    )


def placeholder_rows_for_segment(
    ledger: FleetAcquisitionLedger,
    shell_turn: int,
    *,
    segment_scoreboard_turn: int,
    ship_class: FleetShipClass,
) -> list[FleetShipRecord]:
    """Active build placeholder rows of one class from one segment on this shell turn."""
    return [
        record
        for record, acquisition in _active_build_placeholders(ledger, shell_turn)
        if acquisition.segment_scoreboard_turn == segment_scoreboard_turn
        and acquisition.ship_class == ship_class
    ]


def _active_build_placeholders(
    ledger: FleetAcquisitionLedger,
    shell_turn: int,
) -> Iterator[tuple[FleetShipRecord, BuildPlaceholderAcquisition]]:
    for record in ledger.records:
        if record.disposition != "active":
            continue
        acquisition = scoreboard_acquisition(record, shell_turn)
        if isinstance(acquisition, BuildPlaceholderAcquisition):
            yield record, acquisition


def scoreboard_acquisition(
    record: FleetShipRecord,
    shell_turn: int,
) -> ScoreboardAcquisition | None:
    """Decode the acquisition this shell turn's ``scoreboard_delta`` evidence records, if any.

    A seeded homeworld starting ship decodes as ``StartingInventoryAcquisition``;
    a positive warship or freighter delta as ``BuildPlaceholderAcquisition``. Other
    ``scoreboard_delta`` events record no acquisition. Raises
    ``MalformedScoreboardAcquisitionError`` when a payload breaks its writer's shape.
    """
    for event in record.events:
        if event.kind != "scoreboard_delta" or event.turn != shell_turn:
            continue
        acquisition = _acquisition_from_payload(event.payload)
        if acquisition is not None:
            return acquisition
    return None


def starting_inventory_acquisition(record: FleetShipRecord) -> StartingInventoryAcquisition | None:
    """The homeworld starting ship a ``scoreboard_delta`` seed event records, on any shell turn.

    Seeds keep their shell turn's event, so a row seeded on an earlier shell turn
    (a late joiner's first row included) still decodes here.
    """
    for event in record.events:
        if event.kind != "scoreboard_delta":
            continue
        acquisition = _acquisition_from_payload(event.payload)
        if isinstance(acquisition, StartingInventoryAcquisition):
            return acquisition
    return None


def _acquisition_from_payload(payload: dict[str, object]) -> ScoreboardAcquisition | None:
    if payload.get("homeworldStartingInventory") is True:
        return StartingInventoryAcquisition(ship_class=_payload_ship_class(payload))
    warship_delta = _payload_int(payload, "warshipDelta") or 0
    freighter_delta = _payload_int(payload, "freighterDelta") or 0
    if warship_delta <= 0 and freighter_delta <= 0:
        return None
    return BuildPlaceholderAcquisition(
        ship_class=_payload_ship_class(payload),
        segment_scoreboard_turn=_required_payload_int(payload, "segmentScoreboardTurn"),
    )


def _payload_ship_class(payload: dict[str, object]) -> FleetShipClass:
    match payload.get("shipClass"):
        case "warship" | "freighter" as ship_class:
            return ship_class
        case other:
            raise MalformedScoreboardAcquisitionError(
                f"scoreboard_delta shipClass must be 'warship' or 'freighter', got {other!r}"
            )


def _payload_int(payload: dict[str, object], key: str) -> int | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise MalformedScoreboardAcquisitionError(
            f"scoreboard_delta {key} must be an integer, got {value!r}"
        )
    return value


def _required_payload_int(payload: dict[str, object], key: str) -> int:
    value = _payload_int(payload, key)
    if value is None:
        raise MalformedScoreboardAcquisitionError(f"scoreboard_delta build payload has no {key}")
    return value


def _scoreboard_delta_event(
    *,
    turn: int,
    ship_class: FleetShipClass,
    build_count: int,
    segment_scoreboard_turn: int,
) -> FleetEvidenceEvent:
    """A build placeholder's acquisition: its class's build count on its segment."""
    return FleetEvidenceEvent(
        event_id=str(uuid.uuid4()),
        kind="scoreboard_delta",
        turn=turn,
        source=SCOREBOARD_SOURCE,
        payload={
            "shipClass": ship_class,
            "warshipDelta": build_count if ship_class == "warship" else 0,
            "freighterDelta": build_count if ship_class == "freighter" else 0,
            "segmentScoreboardTurn": segment_scoreboard_turn,
        },
    )
