"""Fleet compute services over an in-memory stored-turn chain for tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from api.analytics.fleet.held_solutions import FleetInferenceMaterialization, FleetInferenceSupport
from api.analytics.fleet.injected_services import FleetComputeServices
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.turn_context import BoundFleetTurnReads
from api.compute.scope_node_view import ScopeNodeViews
from api.concepts.ship_id_holds import opening_starter_evidence_lookup, ship_id_census_lookup
from api.models.game import TurnInfo

from api_test_support.game_info_test_helpers import host_processed_turn_as


def turn_chain_through(turn: TurnInfo) -> dict[int, TurnInfo]:
    """Stored host-processed turns 1..T built from one shell snapshot (roster-stable chain).

    Each entry is ``turn`` restamped by ``host_processed_turn_as``.
    """
    return {
        turn_number: host_processed_turn_as(turn, turn_number)
        for turn_number in range(1, turn.settings.turn + 1)
    }


def turn_chain_with_empty_earlier_boards(turn: TurnInfo) -> dict[int, TurnInfo]:
    """Stored chain through ``turn`` whose earlier turns carry no scoreboard.

    The sample board at the first reliable accelerated turn would seed placeholders
    from its totals; callers that assert on the last turn's fleet alone start from
    empty earlier boards.
    """
    stored_turns = turn_chain_through(replace(turn, scores=[]))
    stored_turns[turn.settings.turn] = turn
    return stored_turns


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

    return fleet_compute_services_over_turns(
        persistence=persistence,
        game_id=game_id if game_id is not None else turn.game.id,
        perspective=perspective,
        load_turn=load_turn,
        scope_views=scope_views,
        inference_materialization=inference_materialization,
    )


def fleet_turn_reads_over(load_turn: Callable[[int], TurnInfo | None]) -> BoundFleetTurnReads:
    """Fleet turn reads whose ship id censuses and opening evidence derive from ``load_turn``."""
    return BoundFleetTurnReads(
        load_turn=load_turn,
        ship_id_census=ship_id_census_lookup(load_turn),
        opening_starter_evidence=opening_starter_evidence_lookup(load_turn),
    )


def fleet_compute_services_over_turns(
    *,
    persistence: FleetSnapshotPersistenceService,
    game_id: int,
    perspective: int,
    load_turn: Callable[[int], TurnInfo | None],
    scope_views: ScopeNodeViews,
    inference_materialization: FleetInferenceMaterialization | None = None,
) -> FleetComputeServices:
    """Fleet services whose turn reads are ``fleet_turn_reads_over(load_turn)``."""
    turns = fleet_turn_reads_over(load_turn)
    return FleetComputeServices(
        persistence=persistence,
        game_id=game_id,
        perspective=perspective,
        load_turn=turns.load_turn,
        scope_views=scope_views,
        ship_id_census=turns.ship_id_census,
        opening_starter_evidence=turns.opening_starter_evidence,
        inference_materialization=inference_materialization,
    )
