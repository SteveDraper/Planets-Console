"""Visibility history compute orchestrator registration surface.

The history of turn T is the union of the turn's own saved coverage and the saved
history of the turn before it. Each step reads those two documents and no other.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.visibility.compute import extend_cumulative_coverage
from api.analytics.visibility.compute_orchestration import (
    VISIBILITY_COVERAGE_STEP,
    SavedCoveragePolicy,
    require_stored_turn,
)
from api.analytics.visibility.compute_services import resolve_visibility_services
from api.analytics.visibility.constants import ANALYTIC_ID, HISTORY_ANALYTIC_ID
from api.analytics.visibility.types import (
    CUMULATIVE_COVERAGE,
    SINGLE_TURN_COVERAGE,
    TurnCoverage,
)
from api.compute.persistence import PersistDeferredError, PersistDependencyRecovery
from api.compute.profile import AnalyticComputeProfile, ComputeStepSpec
from api.compute.scope import (
    ComputeScope,
    compute_scope_to_export_scope,
    format_compute_scope_key,
)
from api.compute.wire import StepResult
from api.concepts.accelerated_scoreboard import prior_chain_turn

VISIBILITY_HISTORY_STEP = "union"

VISIBILITY_HISTORY_COMPUTE_PROFILE = AnalyticComputeProfile(
    steps=(ComputeStepSpec(step_kind=VISIBILITY_HISTORY_STEP, backend="thread"),),
)


@dataclass(frozen=True)
class HistoryJob:
    """Input of the union step. ``prior`` is None at the start of the chain."""

    turn_coverage: TurnCoverage
    prior: TurnCoverage | None
    invalidation_generation: int


@dataclass(frozen=True)
class HistoryUnion:
    """History to save, with the invalidation generation read before its inputs."""

    history: TurnCoverage
    invalidation_generation: int


@dataclass(frozen=True)
class MissingHistoryInput:
    """A saved input is gone, such as when its turn was stored again after planning.

    ``recovery`` names the input's scope, which must run before the history can.
    """

    recovery: PersistDependencyRecovery


def build_visibility_history_job(
    scope: ComputeScope,
    *,
    ctx: AnalyticQueryContext,
    **_kwargs: object,
) -> HistoryJob | MissingHistoryInput:
    """Read the scope's inputs, after the generation its save is checked against.

    They come from storage, not from the orchestrator's dependency outputs, which
    leave out a dependency that was already saved when the work was planned.
    """
    export_scope = compute_scope_to_export_scope(scope)
    position = (export_scope.game_id, export_scope.perspective)
    persistence = resolve_visibility_services(ctx).persistence
    generation = persistence.invalidation_generation(*position)

    turn_coverage = persistence.find_coverage(SINGLE_TURN_COVERAGE, *position, export_scope.turn)
    if turn_coverage is None:
        return MissingHistoryInput(
            PersistDependencyRecovery(
                dependency_scope=replace(scope, analytic_id=ANALYTIC_ID),
                step_kind=VISIBILITY_COVERAGE_STEP,
            )
        )

    turn = require_stored_turn(ctx, HISTORY_ANALYTIC_ID, export_scope)
    prior_turn = prior_chain_turn(turn.settings, export_scope.turn)
    prior = None
    if prior_turn is not None:
        prior = persistence.find_coverage(CUMULATIVE_COVERAGE, *position, prior_turn)
        if prior is None:
            return MissingHistoryInput(
                PersistDependencyRecovery(
                    dependency_scope=replace(scope, turn=prior_turn),
                    step_kind=VISIBILITY_HISTORY_STEP,
                )
            )
    return HistoryJob(turn_coverage=turn_coverage, prior=prior, invalidation_generation=generation)


def run_visibility_history(job: HistoryJob | MissingHistoryInput) -> StepResult:
    """Add one turn's coverage to the history; ``persist`` saves it or waits for the input."""
    if isinstance(job, MissingHistoryInput):
        return StepResult(outcome="persist", payload=job)
    return StepResult(
        outcome="persist",
        payload=HistoryUnion(
            history=extend_cumulative_coverage(job.prior, job.turn_coverage),
            invalidation_generation=job.invalidation_generation,
        ),
    )


class VisibilityHistoryPersistencePolicy(SavedCoveragePolicy):
    """Persistence hooks for visibility history scopes."""

    def persist(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: object,
    ) -> None:
        """Save the history, or raise ``PersistDeferredError`` to rebuild a missing input first."""
        if isinstance(result_wire, MissingHistoryInput):
            missing = result_wire.recovery.dependency_scope
            raise PersistDeferredError(
                f"{format_compute_scope_key(scope)} needs the saved result of "
                f"{format_compute_scope_key(missing)}",
                recovery=result_wire.recovery,
            )
        if not isinstance(result_wire, HistoryUnion):
            raise TypeError(
                "visibility history persist requires HistoryUnion or MissingHistoryInput, "
                f"got {type(result_wire).__name__}"
            )
        self._save(
            ctx,
            scope,
            result_wire.history,
            expected_generation=result_wire.invalidation_generation,
        )


VISIBILITY_HISTORY_PERSISTENCE_POLICY = VisibilityHistoryPersistencePolicy(CUMULATIVE_COVERAGE)
