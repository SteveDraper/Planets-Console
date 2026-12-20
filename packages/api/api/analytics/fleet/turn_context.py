"""Shared read-only turn inputs for per-player fleet materialization."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from api.analytics.fleet.scoreboard_ship_totals import compute_max_ship_id_bound
from api.concepts.ship_id_holds import OpeningStarterEvidenceLookup, ShipIdCensusLookup
from api.models.game import TurnInfo


@runtime_checkable
class FleetTurnReads(Protocol):
    """The stored-turn reads a fleet turn context is built from, for one game and perspective.

    ``FleetComputeServices`` satisfies it structurally.
    """

    load_turn: Callable[[int], TurnInfo | None]
    ship_id_census: ShipIdCensusLookup
    opening_starter_evidence: OpeningStarterEvidenceLookup


@dataclass(frozen=True)
class FleetTurnContext:
    """Global RST-derived inputs computed once per shell turn."""

    turn: TurnInfo
    max_ship_id_bound: int | None

    @classmethod
    def from_turn(cls, turn: TurnInfo) -> FleetTurnContext:
        return cls(
            turn=turn,
            max_ship_id_bound=compute_max_ship_id_bound(turn),
        )
