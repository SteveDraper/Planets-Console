"""Which scoreboard rows belong to a turn.

A scoreboard row belongs to a turn when it reports that turn: ``score.turn ==
turn.settings.turn``. A pre-host turn of an open accelerated start (``settings.turn``
past ``game.turn``) carries only the game's turn-1 board, so none of its rows belong to it.
Planets.nu boards do not mix turns: a turn's rows either all belong to it or none do.
"""

from __future__ import annotations

from collections.abc import Iterator

from api.models.game import TurnInfo
from api.models.player import Score


def is_current_turn_score(score: Score, turn: TurnInfo) -> bool:
    """True when ``score`` reports ``turn``."""
    return score.turn == turn.settings.turn


def iter_current_turn_scores(turn: TurnInfo) -> Iterator[Score]:
    """Yield the scoreboard rows that belong to ``turn``."""
    return (score for score in turn.scores if is_current_turn_score(score, turn))
