"""The rule for what a run does with a stored scoreboard row."""

from __future__ import annotations

from enum import StrEnum

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.military_score_inference.prior_fleet_walk import row_awaits_its_walk
from api.analytics.military_score_inference.search_effort import SearchEffortLevel
from api.models.game import TurnInfo
from api.serialization.inference_row_persistence import PersistedInferenceRow


class StoredRowUse(StrEnum):
    """What a run at a search effort level does with the row stored for its scope."""

    AWAIT_WALK = "await_walk"
    """Submit the row's walk: it replaces the prior fleet, and with it the stored row."""
    IMPROVE = "improve"
    """Solve again: the level can find more than the stored row holds."""
    SHOW = "show"
    """Show the stored row as it is."""


def stored_row_use(
    stored: PersistedInferenceRow,
    level: SearchEffortLevel | None,
    ctx: AnalyticQueryContext | None,
    turn: TurnInfo,
    *,
    game_id: int,
    perspective: int,
    player_id: int,
) -> StoredRowUse:
    """The one rule for a stored row: await its walk, else improve it, else show it.

    The walk comes first because it replaces the row, so improving that row is
    wasted. Without a ``level`` a row is never improved, and without a ``ctx``
    it never awaits a walk.
    """
    if row_awaits_its_walk(
        ctx, turn, game_id=game_id, perspective=perspective, player_id=player_id
    ):
        return StoredRowUse.AWAIT_WALK
    if level is not None and stored.can_gain_from(level):
        return StoredRowUse.IMPROVE
    return StoredRowUse.SHOW
