"""Scores-analytic reading of accelerated-start and prior scoreboard rows.

The accelerated-start rules themselves (baselines, the first reliable row's
segment split) live in ``api.concepts.accelerated_scoreboard``.

A scoreboard row has something to infer from its own deltas only when it belongs to
its turn (``api.concepts.scoreboard_rows``) and that turn is past turn 1 and not an
unreliable accelerated row. A pre-host turn N of an open accelerated start carries only
the game's turn-1 board, so it has nothing to infer, and neither do the backfill rows
2..N-1 that would split it.
"""

from dataclasses import replace

from api.concepts.accelerated_scoreboard import (
    OPENING_BASELINE_DELTA_SOURCE,
    ReportedScoreboardDeltas,
    accelerated_backfill_scoreboard_turns,
    is_unreliable_accelerated_scoreboard_turn,
    reported_scoreboard_deltas,
)
from api.concepts.scoreboard_rows import is_current_turn_score
from api.models.game import GameSettings, TurnInfo
from api.models.player import Score

# Scoreboard ``militarychange`` is stored in 1x integer units. Half-point military
# components (starbase fighters, defense posts) can lose up to one 2x unit when a host-turn
# delta is rounded or when an accelerated-start segment partition subtracts 1x values.
SCOREBOARD_MILITARY_PARTITION_SLACK_2X = 1

PRIOR_ROW_TOTAL_DIFF_DELTA_SOURCE = "prior_row_total_diff"


def scoreboard_host_turn(scoreboard_turn: int) -> int | None:
    """Host turn whose delta is shown on a scoreboard row (row turn N shows host turn N-1)."""
    if scoreboard_turn <= 1:
        return None
    return scoreboard_turn - 1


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


def needs_accelerated_backfill(scoreboard_turn: int, settings: GameSettings) -> bool:
    """Whether this unreliable accelerated row should be filled from the first reliable split."""
    return scoreboard_turn in accelerated_backfill_scoreboard_turns(settings)


def _build_deltas_are_zero(deltas: ReportedScoreboardDeltas) -> bool:
    return (
        deltas.military_delta_2x == 0
        and deltas.warship_delta == 0
        and deltas.freighter_delta == 0
        and deltas.priority_point_delta == 0
    )


def scoreboard_row_deltas_from_prior_totals(
    score: Score,
    prior_score: Score,
) -> tuple[int, int, int, int]:
    """Infer per-row deltas when change columns are missing (e.g. spectator loads)."""
    return (
        2 * (score.militaryscore - prior_score.militaryscore),
        score.capitalships - prior_score.capitalships,
        score.freighters - prior_score.freighters,
        score.prioritypoints - prior_score.prioritypoints,
    )


def observation_deltas_from_score(
    score: Score,
    turn: TurnInfo,
    *,
    prior_score: Score | None = None,
) -> ReportedScoreboardDeltas:
    """Return scoreboard-row deltas for the reported host turn on this row.

    The non-accelerated opening reveal stays on ``opening_baseline`` when the
    prior row is the all-zero turn 1 board. On any other row, zero build deltas
    fall back to that prior row's totals when one is given.
    """
    reported = reported_scoreboard_deltas(score, turn)
    if (
        reported.delta_source == OPENING_BASELINE_DELTA_SOURCE
        or prior_score is None
        or not _build_deltas_are_zero(reported)
    ):
        return reported
    from_totals = scoreboard_row_deltas_from_prior_totals(score, prior_score)
    if from_totals == (0, 0, 0, 0):
        return reported
    military_delta_2x, warship_delta, freighter_delta, priority_point_delta = from_totals
    return replace(
        reported,
        military_delta_2x=military_delta_2x,
        warship_delta=warship_delta,
        freighter_delta=freighter_delta,
        priority_point_delta=priority_point_delta,
        delta_source=PRIOR_ROW_TOTAL_DIFF_DELTA_SOURCE,
    )
