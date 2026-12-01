"""Fleet compute scope identity: one node per (perspective, turn, player).

Light on purpose: it imports only the compute scope types and the fleet
constants, so scores and services can name a fleet node without loading the
fleet compute plane.
"""

from __future__ import annotations

from api.analytics.fleet.constants import ANALYTIC_ID
from api.compute.scope import ComputeScope, ScopeKeySpec

FLEET_SCOPE_KEY_SPEC = ScopeKeySpec(axes=("perspective", "turn", "player_id"))


def fleet_compute_scope(
    *,
    game_id: int,
    perspective: int,
    turn: int,
    player_id: int,
) -> ComputeScope:
    """The compute scope of one player's fleet ledger at one turn.

    Every axis of ``FLEET_SCOPE_KEY_SPEC`` is concrete and the fleet scope
    carries no parameters, so this is the whole identity of a fleet node.
    """
    return ComputeScope(
        analytic_id=ANALYTIC_ID,
        game_id=game_id,
        perspective=perspective,
        turn=turn,
        player_id=player_id,
    )
