"""Scores-analytic reading of accelerated-start scoreboard rows.

The accelerated-start rules themselves (baselines, the first reliable row's
segment split) live in ``api.concepts.accelerated_scoreboard``.

A scoreboard row has something to infer from its own deltas only when
``api.concepts.scoreboard_rows.has_inferable_scoreboard_row`` holds: it belongs to
its turn, and that turn is past turn 1 and not an unreliable accelerated row. A
pre-host turn N of an open accelerated start carries only the game's turn-1 board, so
it has nothing to infer, and neither do the backfill rows 2..N-1 that would split it.
"""

from api.concepts.accelerated_scoreboard import accelerated_backfill_scoreboard_turns
from api.models.game import GameSettings

# Scoreboard ``militarychange`` is stored in 1x integer units. Half-point military
# components (starbase fighters, defense posts) can lose up to one 2x unit when a host-turn
# delta is rounded or when an accelerated-start segment partition subtracts 1x values.
SCOREBOARD_MILITARY_PARTITION_SLACK_2X = 1


def scoreboard_host_turn(scoreboard_turn: int) -> int | None:
    """Host turn whose delta is shown on a scoreboard row (row turn N shows host turn N-1)."""
    if scoreboard_turn <= 1:
        return None
    return scoreboard_turn - 1


def needs_accelerated_backfill(scoreboard_turn: int, settings: GameSettings) -> bool:
    """Whether this unreliable accelerated row should be filled from the first reliable split."""
    return scoreboard_turn in accelerated_backfill_scoreboard_turns(settings)
