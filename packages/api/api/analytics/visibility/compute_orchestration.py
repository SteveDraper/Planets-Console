"""Visibility compute orchestrator registration surface."""

from __future__ import annotations

from dataclasses import dataclass

from api.analytics.export_context import AnalyticQueryContext, export_service_for
from api.analytics.export_types import ExportScope
from api.analytics.visibility.compute import build_turn_coverage
from api.analytics.visibility.compute_services import (
    VisibilityComputeServices,
    resolve_visibility_services,
)
from api.analytics.visibility.constants import ANALYTIC_ID
from api.analytics.visibility.types import (
    SINGLE_TURN_COVERAGE,
    SavedCoverageType,
    TurnCoverage,
)
from api.compute.profile import AnalyticComputeProfile, ComputeStepSpec
from api.compute.scope import ComputeScope, ScopeKeySpec, compute_scope_to_export_scope
from api.compute.wire import StepResult
from api.evidence_losses import EMPTY_EVIDENCE_WATCH, EvidenceWatch
from api.exceptions import NotFoundError, turn_not_stored_client_detail
from api.models.game import TurnInfo

VISIBILITY_COVERAGE_STEP = "coverage"

VISIBILITY_SCOPE_KEY_SPEC = ScopeKeySpec(axes=("perspective", "turn"))

VISIBILITY_COMPUTE_PROFILE = AnalyticComputeProfile(
    steps=(ComputeStepSpec(step_kind=VISIBILITY_COVERAGE_STEP, backend="thread"),),
)


@dataclass(frozen=True)
class CoverageJob:
    """Input of the coverage step.

    Other readers share ``turn``, so the step must not change it.
    """

    turn: TurnInfo
    turn_number: int
    invalidation_generation: int


@dataclass(frozen=True)
class CalculatedCoverage:
    """Coverage to save, with the invalidation generation read before its turn."""

    turn_coverage: TurnCoverage
    invalidation_generation: int


def require_stored_turn(
    ctx: AnalyticQueryContext, analytic_id: str, scope: ExportScope
) -> TurnInfo:
    """The stored turn a job of ``analytic_id`` needs; raises ``NotFoundError`` without it."""
    turn = ctx.load_turn(scope.turn)
    if turn is None:
        raise NotFoundError(
            f"{analytic_id} needs turn {scope.turn} of game {scope.game_id} "
            f"perspective {scope.perspective}, which is not stored",
            client_detail=turn_not_stored_client_detail(scope.turn),
        )
    return turn


def build_visibility_coverage_job(
    scope: ComputeScope,
    *,
    ctx: AnalyticQueryContext,
    **_kwargs: object,
) -> CoverageJob:
    """Load the scope's turn, after the generation its save is checked against."""
    export_scope = compute_scope_to_export_scope(scope)
    generation = VISIBILITY_PERSISTENCE_POLICY.invalidation_generation(ctx, scope)
    turn = require_stored_turn(ctx, ANALYTIC_ID, export_scope)
    return CoverageJob(turn=turn, turn_number=export_scope.turn, invalidation_generation=generation)


def run_visibility_coverage(job: CoverageJob) -> StepResult:
    """Calculate one turn's coverage; ``VisibilityPersistencePolicy.persist`` saves it."""
    return StepResult(
        outcome="persist",
        payload=CalculatedCoverage(
            turn_coverage=build_turn_coverage(job.turn, job.turn_number),
            invalidation_generation=job.invalidation_generation,
        ),
    )


def settled_visibility_result_wire(result_wire: object) -> dict[str, object]:
    """Keep nothing in memory: readers take coverage from storage."""
    del result_wire
    return {}


class SavedCoveragePolicy:
    """Orchestrator persistence hooks that every saved coverage type shares."""

    def __init__(self, coverage_type: SavedCoverageType) -> None:
        self._coverage_type = coverage_type

    def is_satisfied(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> bool:
        export_scope = compute_scope_to_export_scope(scope)
        return resolve_visibility_services(ctx).persistence.has_current_coverage(
            self._coverage_type, export_scope.game_id, export_scope.perspective, export_scope.turn
        )

    def satisfied_result_wire(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> None:
        del ctx, scope
        return None

    def invalidation_generation(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> int:
        export_scope = compute_scope_to_export_scope(scope)
        return resolve_visibility_services(ctx).persistence.invalidation_generation(
            export_scope.game_id, export_scope.perspective
        )

    def watch_evidence(self, ctx: AnalyticQueryContext, root_scope: ComputeScope) -> EvidenceWatch:
        """Watch the saved coverage of the root's perspective."""
        services = export_service_for(ctx, ANALYTIC_ID, VisibilityComputeServices)
        if services is None:
            return EMPTY_EVIDENCE_WATCH
        export_scope = compute_scope_to_export_scope(root_scope)
        return services.persistence.evidence_losses.watch(
            (export_scope.game_id, export_scope.perspective)
        )

    def _save(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        turn_coverage: TurnCoverage,
        *,
        expected_generation: int,
    ) -> None:
        """Save calculated coverage.

        Raises ``DiscardedWorkRefused`` when a turn was stored since the job was
        built, and the orchestrator re-queues the step.
        """
        export_scope = compute_scope_to_export_scope(scope)
        resolve_visibility_services(ctx).persistence.put_coverage(
            self._coverage_type,
            export_scope.game_id,
            export_scope.perspective,
            turn_coverage,
            expected_generation=expected_generation,
        )


class VisibilityPersistencePolicy(SavedCoveragePolicy):
    """Persistence hooks for single-turn visibility scopes."""

    def persist(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: object,
    ) -> None:
        if not isinstance(result_wire, CalculatedCoverage):
            raise TypeError(
                f"visibility persist requires CalculatedCoverage, got {type(result_wire).__name__}"
            )
        self._save(
            ctx,
            scope,
            result_wire.turn_coverage,
            expected_generation=result_wire.invalidation_generation,
        )


VISIBILITY_PERSISTENCE_POLICY = VisibilityPersistencePolicy(SINGLE_TURN_COVERAGE)
