"""Shared fleet/scoreboard shell-submit and stored-evidence helpers for the on-walk test modules."""

from __future__ import annotations

from dataclasses import replace

from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.types import FleetMaterializationProvenance
from api.analytics.military_score_inference.host_turn_targets import HostTurnFunctionalTarget
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeOrchestrator, ComputeRequest
from api.compute.scope import ComputeScope
from api.serialization.inference_row_persistence import PersistedInferenceRow

from tests.off_mode_catch_up_helpers import FLEET_SCORES_REGISTRY, player_ledger
from tests.scores_exports_helpers import put_persisted_row


def fleet_persistence(ctx):
    return ctx.export_services[FLEET_ANALYTIC_ID].persistence


def _hold_pool(*_args, **_kwargs) -> None:
    return None


def held_pool_orchestrator() -> ComputeOrchestrator:
    return ComputeOrchestrator(
        compute_registry=FLEET_SCORES_REGISTRY,
        pool_submitter=_hold_pool,
    )


def shell_scope(ctx, analytic_id: str, turn: int, player_id: int) -> ComputeScope:
    return ComputeScope(
        analytic_id=analytic_id,
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=turn,
        player_id=player_id,
    )


def submit_shell(
    ctx,
    analytic_id: str,
    turn: int,
    player_id: int,
    *,
    orchestrator: ComputeOrchestrator | None = None,
) -> ComputeOrchestrator:
    """Production shell submit: no entry step, so the root is not forced."""
    owner = orchestrator if orchestrator is not None else held_pool_orchestrator()
    owner.submit(ComputeRequest(scope=shell_scope(ctx, analytic_id, turn, player_id), ctx=ctx))
    return owner


def accept_shell(ctx, analytic_id: str, turn: int, player_id: int) -> None:
    submit_shell(ctx, analytic_id, turn, player_id)


def store_final_ledger(persistence, ctx, turn: int, player_id: int, generation: int) -> None:
    """Store a ledger at ``turn`` with every input, stamped with ``generation``."""
    base = player_ledger(player_id, ship_id=turn)
    persistence.put_ledger(
        ctx.game_id,
        ctx.perspective,
        turn,
        player_id,
        replace(
            base,
            provenance=FleetMaterializationProvenance(
                turn_evidence_at_n=True,
                prior_ledger_at_n_minus_1=True,
            ),
            materialization_version=FLEET_MATERIALIZATION_VERSION,
        ),
        evidence_generation=generation,
    )


def store_scoreboard_row(
    ctx,
    host,
    player_id: int,
    turn: int,
    *,
    host_turn_targets: list[HostTurnFunctionalTarget] | None = None,
) -> None:
    """Store a complete scores row for the player at ``turn``."""
    scores = ctx.export_services[SCORES_ANALYTIC_ID]
    put_persisted_row(
        scores.persistence,
        host,
        player_id,
        PersistedInferenceRow(
            status="exact",
            summary="stored",
            solution_count=0,
            is_complete=True,
            solutions=[],
            host_turn_targets=host_turn_targets,
        ),
        game_id=ctx.game_id,
        host_turn=turn,
        perspective_id=ctx.perspective,
    )


def player_node_keys(orchestrator: ComputeOrchestrator, player_id: int) -> set[tuple[str, int]]:
    """The ``(analytic id, turn)`` of each node the orchestrator holds for the player."""
    return {
        (scope.analytic_id, scope.turn)
        for scope in orchestrator.nodes
        if scope.player_id == player_id and isinstance(scope.turn, int)
    }
