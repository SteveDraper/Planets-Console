"""Scoreboard ship totals derived from TurnInfo score rows (compute-plane safe)."""

from __future__ import annotations

from api.concepts.scoreboard_rows import iter_current_turn_scores
from api.concepts.ship_limit import total_reported_ships
from api.models.game import TurnInfo


def compute_max_ship_id_bound(turn: TurnInfo) -> int | None:
    """Upper-bound unknown ship ids from current-turn scoreboard totals and deltas.

    Returns None when the current turn has no scoreboard rows; callers must skip
    id-bound tightening rather than inferring from visible ship lists.
    """
    scores = list(iter_current_turn_scores(turn))
    if not scores:
        return None
    total = total_reported_ships(scores)
    net = sum(score.shipchange + score.freighterchange for score in scores)
    builds = sum(max(0, score.shipchange) + max(0, score.freighterchange) for score in scores)
    return total - net + builds
