"""Per-record ship id rules for fleet ledgers: id bound tightening and the ship id hold rule."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from api.analytics.fleet.field_constraints import (
    built_turn_upper_bound,
    known_positive_component_id,
    known_ship_id_value,
)
from api.analytics.fleet.inferred_acquisition_ingest import (
    BuildPlaceholderAcquisition,
    StartingInventoryAcquisition,
    scoreboard_acquisition,
    starting_inventory_acquisition,
)
from api.analytics.fleet.serialization import append_fleet_evidence_event
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetEvidenceEvent,
    FleetFieldBounded,
    FleetFieldKnown,
    FleetShipRecord,
)
from api.concepts.ship_id_holds import (
    HolderIdentity,
    ShipIdClaim,
    ShipIdHolds,
    is_live_sighting,
    observed_built_turn,
)
from api.exceptions import CoreAPIError
from api.models.components import Hull
from api.models.game import TurnInfo
from api.models.ship import Ship

if TYPE_CHECKING:
    from api.analytics.fleet.turn_context import FleetTurnContext

SCOREBOARD_SOURCE = "scoreboard"


class NotAnIdKnownRecordError(CoreAPIError):
    """A survivor claim was asked of a fleet record whose ship id is not known."""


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
        max_ship_id_bound_for_build_placeholder,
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
                max_bound = max_ship_id_bound_for_build_placeholder(turn)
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


def _is_placeholder_made_on_first_reliable_turn(
    record: FleetShipRecord, holds: ShipIdHolds
) -> bool:
    """A build placeholder made on the first reliable accelerated turn N.

    Players host their accelerated turns separately and in any order, and nothing
    bounds how late, so no hold is sound against such a row.
    """
    first_reliable_turn = holds.first_reliable_accelerated_turn
    return first_reliable_turn is not None and isinstance(
        scoreboard_acquisition(record, first_reliable_turn), BuildPlaceholderAcquisition
    )


def _is_starting_inventory_row(record: FleetShipRecord, holds: ShipIdHolds) -> bool:
    """A seeded starting ship: its built turn 1 is a convention for late joiners."""
    return starting_inventory_acquisition(record) is not None


# Rows the ship id hold rule never rules out, whatever holds their claimed id.
_ID_HOLD_EXEMPTIONS: tuple[Callable[[FleetShipRecord, ShipIdHolds], bool], ...] = (
    _is_placeholder_made_on_first_reliable_turn,
    _is_starting_inventory_row,
)


def id_hold_excluding_turn(
    record: FleetShipRecord, claim: ShipIdClaim, holds: ShipIdHolds
) -> int | None:
    """The turn a different ship held the claimed id after the row's ship existed, else None.

    The row's ship existed by its ``builtTurn`` upper bound ``ub``, and ids never
    change, so a different holder of the id on a turn in ``ub..T-1`` rules the row
    out as the claim's ship. A row with no upper bound, or an exempt row, is never
    ruled out.
    """
    upper_bound = built_turn_upper_bound(record)
    if upper_bound is None:
        return None
    if any(is_exempt(record, holds) for is_exempt in _ID_HOLD_EXEMPTIONS):
        return None
    return holds.other_holder_turn_since(claim, upper_bound)


def id_hold_admits(record: FleetShipRecord, claim: ShipIdClaim, holds: ShipIdHolds) -> bool:
    """Whether the ship id hold rule lets the row be the claim's ship."""
    return id_hold_excluding_turn(record, claim, holds) is None


def claim_from_sighting(ship: Ship, hulls: Mapping[int, Hull]) -> ShipIdClaim:
    """The claim a turn's sighting makes on its id: its hull and shown built turn."""
    return ShipIdClaim(
        ship_id=ship.id,
        identity=HolderIdentity.of(
            ship.hullid if ship.hullid > 0 else None, observed_built_turn(ship), hulls
        ),
    )


def claim_from_survivor(
    record: FleetShipRecord, turn_context: FleetTurnContext, hulls: Mapping[int, Hull]
) -> ShipIdClaim:
    """The claim an id-known row makes on its id, from observation only.

    The hull is the row's known host hull. The built turn is the one the shell turn's
    sighting of the id shows, never the row's ``builtTurn``, which can carry an
    inferred or inherited value; None when the shell turn shows none.
    """
    ship_id = known_ship_id_value(record)
    if ship_id is None:
        raise NotAnIdKnownRecordError(
            f"Fleet record {record.record_id} has no known ship id to claim"
        )
    sighting = next(
        (ship for ship in turn_context.turn.ships if ship.id == ship_id and is_live_sighting(ship)),
        None,
    )
    return ShipIdClaim(
        ship_id=ship_id,
        identity=HolderIdentity.of(
            known_positive_component_id(record.fields.hull),
            observed_built_turn(sighting) if sighting is not None else None,
            hulls,
        ),
    )
