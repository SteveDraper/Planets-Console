"""A scoreboard row's prior fleet, and whether the row awaits its walk.

Scores at turn N reads fleet at N-1 as its prior, except at or below the
analytic export ensure floor, where there is none. With **Backfill earlier
turns** on, the walk is what makes that prior ensure-final, so a row whose
prior is not ensure-final must submit its walk rather than show a stored row.
"""

from __future__ import annotations

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.compute_scope import fleet_compute_scope
from api.analytics.fleet.eliminated_player import player_has_on_walk_root
from api.analytics.fleet.injected_services import lookup_fleet_compute_services
from api.analytics.scoreboard_evidence import prior_fleet_is_incomplete
from api.compute.scope import ComputeScope
from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.models.game import GameSettings, TurnInfo


def prior_fleet_compute_scope(
    *,
    game_id: int,
    perspective: int,
    turn: int,
    player_id: int,
    settings: GameSettings,
) -> ComputeScope | None:
    """Fleet scope for scores@N prior (fleet@(N-1)), or None when not applicable."""
    prior_turn = prior_chain_turn(settings, turn)
    if prior_turn is None:
        return None
    return fleet_compute_scope(
        game_id=game_id,
        perspective=perspective,
        turn=prior_turn,
        player_id=player_id,
    )


def row_awaits_its_walk(
    ctx: AnalyticQueryContext | None,
    turn: TurnInfo,
    *,
    game_id: int,
    perspective: int,
    player_id: int,
) -> bool:
    """Whether this scoreboard row must submit its walk rather than show a stored row.

    True with **Backfill earlier turns** on when the row's prior fleet is
    incomplete (``prior_fleet_is_incomplete``, the rule the row's
    ``prior_fleet_incomplete`` gap uses): the walk is what refreshes it, and a
    stored row computed from the old prior would stand in for it. False with
    the setting off, without fleet services, for a player with no on-walk
    (eliminated on this turn), and for a turn at or below the ensure floor,
    which has no prior fleet.
    """
    if ctx is None:
        return False
    services = lookup_fleet_compute_services(ctx)
    if services is None or not player_has_on_walk_root(turn, player_id):
        return False
    prior = prior_fleet_compute_scope(
        game_id=game_id,
        perspective=perspective,
        turn=turn.settings.turn,
        player_id=player_id,
        settings=turn.settings,
    )
    if prior is None or not ctx.backfill_earlier_turns_enabled():
        return False
    fleet = services.persistence
    return prior_fleet_is_incomplete(
        fleet.get_ledger_metadata(game_id, perspective, prior.turn, player_id),
        prior_turn=prior.turn,
        mark=fleet.evidence_mark(game_id, perspective, player_id),
    )
