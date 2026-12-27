"""Shared setup for off-mode catch-up tests."""

from __future__ import annotations

from api.analytics.fleet import REGISTRATION as FLEET_REGISTRATION
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetEvidenceMark,
    FleetMaterializationProvenance,
    FleetShipRecord,
    FleetShipRecordFields,
    PersistedFleetLedger,
)
from api.analytics.scores import REGISTRATION as SCORES_REGISTRATION
from api.compute.orchestrator import ComputeNodeRun, ComputeOrchestrator
from api.compute.pools import PoolStepWork
from api.compute.profile import ComputeStepSpec
from api.compute.registry import build_compute_registry
from api.compute.scope import ComputeScope, compute_scope_to_export_scope
from api.compute.submission_open import SubmissionOpen
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api_test_support.export_chain_test_fixtures import export_chain_query_context

from tests.compute_dag_test_helpers import walk_and_plan
from tests.fleet_exports_helpers import host_turn_at

FLEET_SCORES_REGISTRY = build_compute_registry((FLEET_REGISTRATION, SCORES_REGISTRATION))


def player_ledger(player_id: int, *, ship_id: int) -> PersistedFleetLedger:
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(
            player_id=player_id,
            records=[
                FleetShipRecord(
                    record_id=f"ship-{ship_id}",
                    fields=FleetShipRecordFields(),
                ),
            ],
        ),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=False,
            prior_ledger_at_n_minus_1=True,
        ),
        materialization_version=FLEET_MATERIALIZATION_VERSION,
    )


def store_generation(
    persistence,
    game_id,
    perspective,
    turn,
    player_id,
    generation,
    *,
    ship_id,
):
    persistence.put_ledger(
        game_id,
        perspective,
        turn,
        player_id,
        player_ledger(player_id, ship_id=ship_id),
        evidence_generation=generation,
    )


def write_evidence_mark(
    persistence,
    game_id,
    perspective,
    player_id,
    *,
    generation,
    applies_from,
):
    """Write one evidence mark without walking ledgers."""
    mark = FleetEvidenceMark(
        evidence_generation=generation,
        applies_from_turn=applies_from,
    )
    place = (game_id, perspective, player_id)
    is_stored = persistence.replace_evidence_mark_if_unchanged(
        *place, expected=persistence.stored_evidence_mark(*place), updated=mark
    )
    assert is_stored, "another thread moved the mark during this write"


def context_at_turn(
    sample_turn,
    turn_number: int,
    *,
    persistence: InferenceRowPersistenceService | None = None,
):
    """Host turn ``turn_number`` and its context; scores rows go to ``persistence``, if any."""
    host, stored = host_turn_at(sample_turn, turn_number)
    ctx = export_chain_query_context(host, persistence=persistence, stored_turns=stored)
    return host, ctx


def planned_scope_keys(ctx, analytic_id, turn, player_id):
    scope = ComputeScope(
        analytic_id=analytic_id,
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=turn,
        player_id=player_id,
    )
    planned = walk_and_plan(
        ctx,
        analytic_id,
        compute_scope_to_export_scope(scope),
        compute_registry=FLEET_SCORES_REGISTRY,
        force_root=True,
    )
    return {(node.scope.analytic_id, node.scope.turn) for node in planned}


def open_turn_fields(open_turn: int, turn: int) -> dict[str, object]:
    """Off-mode open on a persist wire: carried backfill is off."""
    return {
        "openTurn": open_turn,
        "catchUp": turn < open_turn,
        "backfillEarlierTurns": False,
    }


def install_submission_root(
    orchestrator: ComputeOrchestrator,
    game_id: int,
    perspective: int,
    player_id: int,
    turn: int,
):
    """In-flight submission root on ``orchestrator`` whose open turn is ``turn``."""
    scope = ComputeScope(
        analytic_id=FLEET_ANALYTIC_ID,
        game_id=game_id,
        perspective=perspective,
        turn=turn,
        player_id=player_id,
    )
    node = ComputeNodeRun(
        scope=scope,
        dependency_scopes=(),
        state="waiting_deps",
        submission_open=SubmissionOpen(open_turn=turn),
    )
    orchestrator.nodes[scope] = node
    return node


def fleet_wire_capturing_orchestrator() -> tuple[ComputeOrchestrator, list[dict[str, object]]]:
    """Fleet and scores orchestrator whose pool runs nothing, and the fleet job wires it was handed.

    A fleet step's wire is built as it is handed to the pool. Scores steps are
    accepted and left unbuilt.
    """
    fleet_wires: list[dict[str, object]] = []

    def capture(node: ComputeNodeRun, _step: ComputeStepSpec, *, work: PoolStepWork) -> None:
        if node.scope.analytic_id != FLEET_ANALYTIC_ID:
            return
        wire = work.job_wire_for(node.scope)
        assert isinstance(wire, dict)
        fleet_wires.append(wire)

    orchestrator = ComputeOrchestrator(
        compute_registry=FLEET_SCORES_REGISTRY,
        pool_submitter=capture,
    )
    return orchestrator, fleet_wires


__all__ = [
    "FLEET_SCORES_REGISTRY",
    "context_at_turn",
    "fleet_wire_capturing_orchestrator",
    "install_submission_root",
    "open_turn_fields",
    "planned_scope_keys",
    "player_ledger",
    "store_generation",
    "write_evidence_mark",
]
