"""Scoreboard ship totals derived from TurnInfo score rows (compute-plane safe)."""

from __future__ import annotations

from api.concepts.scoreboard_deltas import scoreboard_row_changes
from api.concepts.scoreboard_rows import iter_current_turn_scores
from api.concepts.ship_limit import reported_ships_for_score
from api.models.game import TurnInfo
from api.models.player import Score


def compute_max_ship_id_bound(turn: TurnInfo) -> int | None:
    """Upper-bound unknown ship ids from current-turn scoreboard totals and deltas.

    Sums each row's prior ship total plus its builds this turn. Returns None when
    the current turn has no scoreboard rows; callers must skip id-bound tightening
    rather than inferring from visible ship lists.
    """
    scores = list(iter_current_turn_scores(turn))
    if not scores:
        return None
    return sum(_row_ship_id_bound(score) for score in scores)


def _row_ship_id_bound(score: Score) -> int:
    """One row's prior ship total plus its ship builds this turn.

    A row whose changes are not known (an unknown or late-joiner row) contributes
    its current total: prior plus builds, taking no losses that turn.
    """
    total = reported_ships_for_score(score)
    changes = scoreboard_row_changes(score)
    if changes is None:
        return total
    net = changes.ships + changes.freighters
    builds = max(0, changes.ships) + max(0, changes.freighters)
    return total - net + builds
