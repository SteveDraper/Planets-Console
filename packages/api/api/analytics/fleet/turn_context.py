"""Shared read-only turn inputs for per-player fleet materialization."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from api.analytics.fleet.scoreboard_ship_totals import compute_max_ship_id_bound
from api.concepts.ship_id_holds import (
    OpeningStarterEvidenceLookup,
    ShipIdCensusLookup,
    ShipIdHolds,
    live_sightings_by_id,
)
from api.models.game import TurnInfo
from api.models.ship import Ship


@runtime_checkable
class FleetTurnReads(Protocol):
    """The stored-turn reads a fleet turn context is built from, for one game and perspective.

    ``FleetComputeServices`` and ``BoundFleetTurnReads`` satisfy it structurally.
    """

    load_turn: Callable[[int], TurnInfo | None]
    ship_id_census: ShipIdCensusLookup
    opening_starter_evidence: OpeningStarterEvidenceLookup


@dataclass(frozen=True)
class BoundFleetTurnReads:
    """Fleet turn reads held as plain callables."""

    load_turn: Callable[[int], TurnInfo | None]
    ship_id_census: ShipIdCensusLookup
    opening_starter_evidence: OpeningStarterEvidenceLookup


def with_memoized_turn_loads(turns: FleetTurnReads) -> BoundFleetTurnReads:
    """The same reads, with each stored turn loaded at most once.

    For one materialization call on one thread; the memo is not shared.
    """
    loaded_turns: dict[int, TurnInfo | None] = {}

    def load_turn(turn_number: int) -> TurnInfo | None:
        if turn_number not in loaded_turns:
            loaded_turns[turn_number] = turns.load_turn(turn_number)
        return loaded_turns[turn_number]

    return BoundFleetTurnReads(
        load_turn=load_turn,
        ship_id_census=turns.ship_id_census,
        opening_starter_evidence=turns.opening_starter_evidence,
    )


@dataclass(frozen=True)
class FleetTurnContext:
    """Global RST-derived inputs computed once per shell turn.

    Belongs to the worker thread that builds it: ``ship_id_holds`` memoizes
    without a lock.
    """

    turn: TurnInfo
    max_ship_id_bound: int | None
    live_sightings_by_id: Mapping[int, Ship]
    ship_id_holds: ShipIdHolds

    @classmethod
    def build(cls, turn: TurnInfo, turns: FleetTurnReads) -> FleetTurnContext:
        """The context for shell turn ``turn``, with ship id holds over ``turns``."""
        return cls(
            turn=turn,
            max_ship_id_bound=compute_max_ship_id_bound(turn),
            live_sightings_by_id=live_sightings_by_id(turn),
            ship_id_holds=ShipIdHolds(
                turn,
                turns.ship_id_census,
                turns.opening_starter_evidence,
            ),
        )
