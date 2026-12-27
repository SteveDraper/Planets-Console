"""What a stored scores row mutation superseded, and the mask sweep seam that reports it.

Every ``InferenceRowPersistenceService`` mutator that removes or overwrites
stored rows returns a :class:`RowsSuperseded` naming them, and raises
:class:`RowsSupersededPartially` when it fails after removing some. A
:class:`RowsSupersededTally` runs mutations and keeps what each superseded,
partway or not.

``HullMaskOverrides`` sweeps one player's rows through a
:class:`PlayerScoresRowSweep`; the stack passes its
``InferenceRowPersistenceService``, which implements it. Both import from
here, so neither depends on the other.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from api.exceptions import CoreAPIError
from api.storage.client_details import DATA_NOT_SAVED_CLIENT_DETAIL


@dataclass(frozen=True, slots=True)
class ScoresRowLocation:
    """Where one stored scores row lives within a game."""

    perspective: int
    host_turn: int
    player_id: int


@dataclass(frozen=True, slots=True)
class RowsSuperseded:
    """The stored scores rows of one game that a mutation removed or overwrote.

    ``rows`` maps perspective to player to host turns. A perspective or a
    player with no superseded row is absent, so a report with no rows has an
    empty ``rows``. Build one with :meth:`from_listing` or :meth:`empty`,
    and combine two with :meth:`union`.
    """

    game_id: int
    rows: Mapping[int, Mapping[int, frozenset[int]]]

    @classmethod
    def empty(cls, game_id: int) -> RowsSuperseded:
        """The report of a mutation that superseded nothing."""
        return cls(game_id=game_id, rows={})

    @classmethod
    def from_listing(cls, game_id: int, listed: Iterable[ScoresRowLocation]) -> RowsSuperseded:
        """The report naming each listed row of the game."""
        rows: dict[int, dict[int, set[int]]] = {}
        for location in listed:
            rows.setdefault(location.perspective, {}).setdefault(location.player_id, set()).add(
                location.host_turn
            )
        return cls(
            game_id=game_id,
            rows={
                perspective: {
                    player_id: frozenset(host_turns) for player_id, host_turns in by_player.items()
                }
                for perspective, by_player in rows.items()
            },
        )

    def locations(self) -> Iterable[ScoresRowLocation]:
        """Every row the report names."""
        for perspective, by_player in self.rows.items():
            for player_id, host_turns in by_player.items():
                for host_turn in host_turns:
                    yield ScoresRowLocation(perspective, host_turn, player_id)

    def union(self, other: RowsSuperseded) -> RowsSuperseded:
        """The rows either report names; both must be of the same game."""
        if other.game_id != self.game_id:
            raise CoreAPIError(
                f"cannot union superseded rows of game {self.game_id} and game {other.game_id}"
            )
        return RowsSuperseded.from_listing(self.game_id, [*self.locations(), *other.locations()])


class RowsSupersededPartially(CoreAPIError):
    """A row mutation failed after it had already superseded ``report``'s rows.

    ``cause`` is the failure, also chained as ``__cause__``.
    """

    client_detail = DATA_NOT_SAVED_CLIENT_DETAIL

    def __init__(self, report: RowsSuperseded, cause: Exception) -> None:
        super().__init__(f"stored scores row mutation failed partway: {cause}")
        self.report = report
        self.cause = cause


@dataclass(slots=True)
class RowsSupersededTally:
    """The rows the row mutations run so far superseded, a mutation that failed partway included."""

    report: RowsSuperseded

    def add(self, report: RowsSuperseded) -> None:
        """Count ``report``'s rows as superseded."""
        self.report = self.report.union(report)

    def record(self, mutate: Callable[[], RowsSuperseded]) -> RowsSuperseded:
        """Run one row mutation and add what it superseded.

        A mutation raising :class:`RowsSupersededPartially` has its partial
        report added before the error propagates.
        """
        try:
            superseded = mutate()
        except RowsSupersededPartially as partial_failure:
            self.add(partial_failure.report)
            raise
        self.add(superseded)
        return superseded


class PlayerScoresRowSweep(Protocol):
    """Deletes every stored scores row of one player in a game."""

    def delete_player_rows(self, game_id: int, player_id: int) -> RowsSuperseded: ...
