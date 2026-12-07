"""Shared ship-limit helpers from scoreboard ship counts."""

from __future__ import annotations

from collections.abc import Iterable

from api.concepts.scoreboard_rows import iter_current_turn_scores
from api.models.game import TurnInfo
from api.models.player import Score


def reported_ships_for_score(score: Score) -> int:
    """Capital + freighter count from one scoreboard row."""
    return score.capitalships + score.freighters


def total_reported_ships(scores: Iterable[Score]) -> int:
    """Sum of reported ships across the given scoreboard rows."""
    return sum(reported_ships_for_score(score) for score in scores)


def is_at_or_over_shared_ship_limit(turn: TurnInfo) -> bool:
    """True when the galaxy scoreboard ship total is at/over ``settings.shiplimit``.

    Counts only the rows that belong to ``turn`` (``iter_current_turn_scores``), so a
    pre-host turn whose board reports turn 1 totals zero ships.

    Used as a game-maturity gate (e.g. homeworld soft origin-distance freeze).
    Independent of PLS per-player caps (``shiplimittype != 0``).
    """
    return total_reported_ships(iter_current_turn_scores(turn)) >= turn.settings.shiplimit
