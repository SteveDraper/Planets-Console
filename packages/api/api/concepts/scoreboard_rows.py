"""Which scoreboard rows belong to a turn, and which have deltas of their own to infer from.

A scoreboard row belongs to a turn when it reports that turn: ``score.turn ==
turn.settings.turn``. A pre-host turn of an open accelerated start (``settings.turn``
past ``game.turn``) carries only the game's turn-1 board, so none of its rows belong to it.
Planets.nu boards do not mix turns: a turn's rows either all belong to it or none do.
"""

from __future__ import annotations

from collections.abc import Iterator

from api.concepts.accelerated_scoreboard import is_unreliable_accelerated_scoreboard_turn
from api.models.game import TurnInfo
from api.models.player import Score


def is_current_turn_score(score: Score, turn: TurnInfo) -> bool:
    """True when ``score`` reports ``turn``."""
    return score.turn == turn.settings.turn


def iter_current_turn_scores(turn: TurnInfo) -> Iterator[Score]:
    """Yield the scoreboard rows that belong to ``turn``."""
    return (score for score in turn.scores if is_current_turn_score(score, turn))


def current_turn_score_for_player(turn: TurnInfo, player_id: int) -> Score | None:
    """The row of ``player_id`` that belongs to ``turn``, or None when there is none."""
    return next(
        (score for score in iter_current_turn_scores(turn) if score.ownerid == player_id), None
    )


def has_inferable_scoreboard_row(score: Score, turn: TurnInfo) -> bool:
    """Whether ``score`` reports deltas of its own to infer from on ``turn``.

    The own-row precondition, checked before accelerated backfill is considered: the
    row belongs to its turn, past turn 1 and not on an unreliable accelerated row.
    """
    turn_number = turn.settings.turn
    return (
        turn_number > 1
        and not is_unreliable_accelerated_scoreboard_turn(turn_number, turn.settings)
        and is_current_turn_score(score, turn)
    )
