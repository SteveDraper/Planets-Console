"""Build and require fleet compute services for snapshot chaining."""

from __future__ import annotations

from dataclasses import replace

from api.analytics.compute_context import AnalyticComputeContext
from api.analytics.fleet.held_solutions import FleetInferenceMaterialization, FleetInferenceSupport
from api.analytics.fleet.injected_services import (
    FleetComputeServices,
    resolve_fleet_services,
)
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.compute.scope_node_view import ScopeNodeViews
from api.models.game import TurnInfo


def turn_chain_through(turn: TurnInfo) -> dict[int, TurnInfo]:
    """Build stored turns 1..T from one shell snapshot (roster-stable chain scaffold)."""
    chain: dict[int, TurnInfo] = {}
    for turn_number in range(1, turn.settings.turn + 1):
        chain[turn_number] = replace(
            turn,
            settings=replace(turn.settings, turn=turn_number),
            game=replace(turn.game, turn=turn_number),
        )
    return chain


def build_ephemeral_fleet_compute_services(
    turn: TurnInfo,
    *,
    persistence: FleetSnapshotPersistenceService,
    scope_views: ScopeNodeViews,
    game_id: int | None = None,
    perspective: int = 1,
    stored_turns: dict[int, TurnInfo] | None = None,
    inference: FleetInferenceSupport | None = None,
) -> FleetComputeServices:
    """Fleet services over ``persistence`` and a stored-turn chain held in memory.

    The caller owns ``persistence``, so a scores bundle built beside these
    services can read the same fleet ledger generations.
    """
    resolved_turns = stored_turns if stored_turns is not None else turn_chain_through(turn)

    def load_turn(turn_number: int) -> TurnInfo | None:
        return resolved_turns.get(turn_number)

    inference_materialization = (
        FleetInferenceMaterialization(inference=inference, load_turn=load_turn)
        if inference is not None
        else None
    )

    return FleetComputeServices(
        persistence=persistence,
        game_id=game_id if game_id is not None else turn.game.id,
        perspective=perspective,
        load_turn=load_turn,
        scope_views=scope_views,
        inference_materialization=inference_materialization,
    )


def resolve_fleet_compute_services(ctx: AnalyticComputeContext) -> FleetComputeServices:
    return resolve_fleet_services(ctx.exports)
