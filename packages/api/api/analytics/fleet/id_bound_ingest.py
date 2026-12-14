"""Per-record ship id bound tightening for fleet ledgers."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from api.analytics.fleet.field_constraints import known_built_turn_value
from api.analytics.fleet.inferred_acquisition_ingest import (
    BuildPlaceholderAcquisition,
    StartingInventoryAcquisition,
    scoreboard_acquisition,
)
from api.analytics.fleet.serialization import append_fleet_evidence_event
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetEvidenceEvent,
    FleetFieldBounded,
    FleetFieldKnown,
    FleetShipRecord,
)
from api.models.game import TurnInfo

if TYPE_CHECKING:
    from api.analytics.fleet.turn_context import FleetTurnContext

SCOREBOARD_SOURCE = "scoreboard"


def tighten_inferred_ship_id_bounds_if_computable(
    ledger: FleetAcquisitionLedger,
    turn_context: FleetTurnContext,
) -> None:
    """Tighten id bounds when a max ship-id bound is computable for the shell turn."""
    if turn_context.max_ship_id_bound is None:
        return
    tighten_inferred_ship_id_bounds(
        ledger,
        turn_context.turn,
        shell_turn=turn_context.turn.settings.turn,
    )


def tighten_inferred_ship_id_bounds(
    ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    shell_turn: int,
) -> None:
    """Apply host-turn-appropriate id bounds to inferred rows on this shell turn."""
    from api.analytics.fleet.scoreboard_counts import (
        global_homeworld_starting_ship_id_bound,
        max_ship_id_bound_for_inferred_record,
    )

    for record in ledger.records:
        if record.disposition != "active":
            continue
        if isinstance(record.fields.ship_id, FleetFieldKnown):
            continue
        match scoreboard_acquisition(record, shell_turn):
            case StartingInventoryAcquisition():
                max_bound = global_homeworld_starting_ship_id_bound(turn) or None
            case BuildPlaceholderAcquisition():
                max_bound = max_ship_id_bound_for_inferred_record(
                    turn,
                    shell_turn=shell_turn,
                    built_turn=known_built_turn_value(record),
                )
            case None:
                continue
        if max_bound is None:
            continue
        _apply_ship_id_bound(record, max_bound, shell_turn=shell_turn)


def _apply_ship_id_bound(
    record: FleetShipRecord,
    max_bound: int,
    *,
    shell_turn: int,
) -> None:
    tightened = FleetFieldBounded(operator="lte", value=max_bound)
    if record.fields.ship_id == tightened:
        return
    if isinstance(record.fields.ship_id, FleetFieldBounded):
        if record.fields.ship_id.operator == "lte" and record.fields.ship_id.value <= max_bound:
            return
    record.fields.ship_id = tightened
    append_fleet_evidence_event(
        record,
        FleetEvidenceEvent(
            event_id=str(uuid.uuid4()),
            kind="id_bound_tightened",
            turn=shell_turn,
            source=SCOREBOARD_SOURCE,
            payload={"maxShipId": max_bound},
        ),
    )
