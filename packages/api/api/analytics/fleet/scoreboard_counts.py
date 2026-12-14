"""Scoreboard ship-count aggregation for fleet analytics."""

from __future__ import annotations

from api.analytics.fleet.scoreboard_ship_totals import compute_max_ship_id_bound
from api.analytics.turn_roster import iter_turn_players
from api.concepts.accelerated_scoreboard import (
    homeworld_starting_inventory_counts,
    is_accelerated_backfill_scoreboard_turn,
)
from api.concepts.accelerated_scoreboard_split import (
    first_reliable_row_changes,
    synthetic_scoreboard_before_reported_deltas,
)
from api.concepts.scoreboard_rows import iter_current_turn_scores
from api.models.game import TurnInfo


def global_ship_count_at_synthetic_prior(turn: TurnInfo) -> int | None:
    """Global ship total at host turn N-1 inferred from first reliable accelerated row N.

    Raises ``FirstReliableRowChangesUnknownError`` when a row's changes are not known.
    """
    scores = list(iter_current_turn_scores(turn))
    if not scores:
        return None
    total = 0
    for score in scores:
        prior = synthetic_scoreboard_before_reported_deltas(
            score, first_reliable_row_changes(score, turn)
        )
        total += prior.capitalships + prior.freighters
    return total


def global_homeworld_starting_ship_id_bound(turn: TurnInfo) -> int:
    """Upper bound on ids after each player receives homeworld starting ships.

    Per-player count is the settings snapshot. Zero when that snapshot has no
    starting ships, including when a race baseline still seeds a freighter.
    """
    freighters, warships = homeworld_starting_inventory_counts(turn.settings)
    per_player = warships + freighters
    if per_player <= 0:
        return 0
    return per_player * len(list(iter_turn_players(turn)))


def max_ship_id_bound_for_build_placeholder(
    turn: TurnInfo,
    *,
    segment_scoreboard_turn: int,
) -> int | None:
    """Id upper bound for a build placeholder this shell turn's scoreboard reports.

    The accelerated window's builds (a backfill scoreboard turn) exist by host turn
    N-1, so they take the synthetic-prior total. Window placeholders are made only on
    the first reliable shell N, the one turn that total is computed for.
    """
    if is_accelerated_backfill_scoreboard_turn(segment_scoreboard_turn, turn.settings):
        return global_ship_count_at_synthetic_prior(turn)
    return compute_max_ship_id_bound(turn)
