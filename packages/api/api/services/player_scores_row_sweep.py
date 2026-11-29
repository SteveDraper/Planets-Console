"""The seam through which a hull mask change deletes one player's stored scores rows.

``HullMaskOverrides`` sweeps through a :class:`PlayerScoresRowSweep`; the
stack passes its ``InferenceRowPersistenceService``, which implements it.
Both import from here, so neither depends on the other.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class PlayerRowsDeleted:
    """The host turns, per perspective, at which a sweep deleted one player's stored row.

    Perspectives and each perspective's turns ascend; a perspective with no
    deleted row is absent.
    """

    turns_by_perspective: Mapping[int, tuple[int, ...]]


class PlayerScoresRowSweep(Protocol):
    """Deletes every stored scores row of one player in a game."""

    def delete_player_rows(self, game_id: int, player_id: int) -> PlayerRowsDeleted: ...
