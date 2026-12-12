"""Topology of the homeworld evidence chain.

Each evidence aggregate above the baseline turn is refined from one prior
aggregate. The chain follows ``prior_chain_turn`` except where that starts a new
chain (the first reliable turn N of an accelerated game): the homeworld floor at
the baseline continues the chain there, so N reads the baseline aggregate. A turn
at or below the baseline shows the floor itself.
"""

from __future__ import annotations

from dataclasses import dataclass

from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.models.game import GameSettings
from api.services.stored_turn_info_reader import TurnSettingsReader


@dataclass(frozen=True)
class HomeworldEvidenceChain:
    """The evidence chain of one game perspective, rooted at its baseline floor.

    ``settings`` are the baseline turn's settings; the accelerated count the
    chain reads is the same on every turn of a game.
    """

    settings: GameSettings
    baseline_turn: int

    @classmethod
    def from_baseline(
        cls,
        turn_settings: TurnSettingsReader,
        *,
        game_id: int,
        perspective: int,
        baseline_turn: int,
    ) -> HomeworldEvidenceChain:
        """Build the chain from the baseline turn's stored settings.

        Raises ``NotFoundError`` when the baseline turn is not stored.
        """
        return cls(
            settings=turn_settings(game_id, perspective, baseline_turn),
            baseline_turn=baseline_turn,
        )

    def prior(self, turn: int) -> int | None:
        """The aggregate turn a refine at ``turn`` reads, or None at or below the baseline.

        Above the baseline ``prior_chain_turn`` is never below the baseline, so
        the baseline stands in only where that rule starts a new chain.
        """
        if turn <= self.baseline_turn:
            return None
        prior = prior_chain_turn(self.settings, turn)
        return self.baseline_turn if prior is None else prior

    def turns_read(self, turn: int) -> tuple[int, ...]:
        """Turns whose inputs the aggregate shown at ``turn`` depends on, newest first.

        Walks ``prior`` from ``turn`` down to and including the baseline. A turn
        at or below the baseline shows the floor, so it reads only the baseline.
        """
        cursor: int | None = max(turn, self.baseline_turn)
        turns: list[int] = []
        while cursor is not None:
            turns.append(cursor)
            cursor = self.prior(cursor)
        return tuple(turns)
