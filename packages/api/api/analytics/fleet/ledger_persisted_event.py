"""Fleet per-player ledger persistence notifications, and the drop a superseding save runs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

type DependentRowDrop = Callable[[], None]
"""Deletes the row that read the ledger being superseded.

It runs in the generation-lock hold that writes the new ledger, so it does storage
I/O only: it takes no orchestrator, scheduler or mask lock and runs no listener.
"""


class PlanDependentRowDrop(Protocol):
    """Plans the drop for a save of ``fleet_turn``'s ledger; None when no row reads it.

    Called before the generation-lock hold, so it may read stored settings.
    """

    def __call__(
        self, game_id: int, perspective: int, fleet_turn: int, player_id: int, /
    ) -> DependentRowDrop | None: ...


@dataclass(frozen=True)
class FleetLedgerPersistedEvent:
    """Notification that one player's fleet ledger reached ensure-final persistence."""

    game_id: int
    perspective: int
    fleet_turn: int
    player_id: int
    materialization_version: int
    evidence_generation: int


@dataclass(frozen=True)
class FleetAgeIdentityChanged:
    """One player's on-disk ``ship_id -> built_turn`` map was created, removed, or edited.

    This channel includes approximate writes and generation-behind files.
    It is separate from the ensure-final ledger side channel.
    """

    game_id: int
    perspective: int
    turn: int
    player_id: int
