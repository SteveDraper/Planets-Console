"""Scoreboard ship-count aggregation for fleet analytics."""

from __future__ import annotations

from api.analytics.fleet.scoreboard_ship_totals import compute_max_ship_id_bound
from api.analytics.turn_roster import iter_turn_players
from api.concepts.accelerated_scoreboard import (
    accelerated_start_max_ships_per_player,
    homeworld_starting_inventory_counts,
    is_first_reliable_scoreboard_turn,
)
from api.concepts.scoreboard_rows import iter_current_turn_scores
from api.models.game import TurnInfo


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


def accelerated_start_ship_id_bound(turn: TurnInfo) -> int | None:
    """Id upper bound for every build placeholder made on first reliable accelerated turn N.

    The turn's bound over its current-turn rows, plus, for each roster player with
    no turn-N row, the most ships that player can have made by host turn N-1
    (``accelerated_start_max_ships_per_player``). Players host their accelerated
    turns separately and in any order, so a window build can take an id after
    another player's reported host-turn builds; one bound covers both segments.
    None when the turn has no current-turn rows.
    """
    rows_bound = compute_max_ship_id_bound(turn)
    if rows_bound is None:
        return None
    owners_with_rows = {score.ownerid for score in iter_current_turn_scores(turn)}
    rowless_players = sum(
        1 for player in iter_turn_players(turn) if player.id not in owners_with_rows
    )
    return rows_bound + rowless_players * accelerated_start_max_ships_per_player(turn.settings)


def max_ship_id_bound_for_build_placeholder(turn: TurnInfo) -> int | None:
    """Id upper bound for a build placeholder this shell turn's scoreboard reports.

    The first reliable accelerated turn takes ``accelerated_start_ship_id_bound``;
    every other turn takes the current-turn bound.
    """
    if is_first_reliable_scoreboard_turn(turn.settings.turn, turn.settings):
        return accelerated_start_ship_id_bound(turn)
    return compute_max_ship_id_bound(turn)
