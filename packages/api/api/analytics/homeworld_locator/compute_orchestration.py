"""Homeworld locator compute orchestrator registration surface."""

from __future__ import annotations

from typing import Any

from api.analytics.export_context import AnalyticQueryContext, export_service_for
from api.analytics.homeworld_locator.baseline_ensure import compute_homeworld_baseline
from api.analytics.homeworld_locator.compute_services import (
    HomeworldLocatorComputeServices,
    resolve_homeworld_services,
)
from api.analytics.homeworld_locator.constants import ANALYTIC_ID
from api.analytics.homeworld_locator.evidence_ensure import (
    record_evidence_refine_step_report,
    refine_homeworld_evidence_step,
)
from api.analytics.homeworld_locator.serialization import (
    homeworld_evidence_aggregate_from_json,
    homeworld_evidence_aggregate_to_json,
    homeworld_locator_game_state_from_json,
    homeworld_locator_game_state_to_json,
)
from api.compute.profile import AnalyticComputeProfile, ComputeStepSpec
from api.compute.scope import WILDCARD, ComputeScope, ScopeKeySpec, compute_scope_to_export_scope
from api.compute.wire import StepResult
from api.concepts.homeworld_layout import is_homeworld_locator_available
from api.errors import ValidationError
from api.evidence_losses import EMPTY_EVIDENCE_WATCH, EvidenceWatch
from api.models.game import TurnInfo

HOMEWORLD_BASELINE_STEP = "baseline"
HOMEWORLD_REFINE_STEP = "refine"

HOMEWORLD_SCOPE_KEY_SPEC = ScopeKeySpec(axes=("perspective", "turn"))

HOMEWORLD_COMPUTE_PROFILE = AnalyticComputeProfile(
    steps=(
        ComputeStepSpec(step_kind=HOMEWORLD_BASELINE_STEP, backend="inline"),
        ComputeStepSpec(step_kind=HOMEWORLD_REFINE_STEP, backend="inline"),
    ),
)

# Inline-only job-wire keys (not JSON-serializable across pool boundaries).
_COMPUTE_SERVICES_KEY = "computeServices"
_QUERY_CONTEXT_KEY = "queryContext"
_TURN_KEY = "turn"

# Job-wire and persist-payload key: the invalidation generation read before the
# step's inputs. The save is refused once it has moved.
_INVALIDATION_GENERATION_KEY = "invalidationGeneration"


def _loaded_turn(job_wire: dict[str, Any], *, step_kind: str) -> TurnInfo:
    """The turn the job-wire builder loaded.

    Other readers share this object, so a step must not change it.
    """
    turn = job_wire.get(_TURN_KEY)
    if not isinstance(turn, TurnInfo):
        raise TypeError(
            f"homeworld {step_kind} job wire requires {_TURN_KEY} (TurnInfo), "
            f"got {type(turn).__name__}"
        )
    return turn


def _expected_generation(wire: dict[str, Any]) -> int:
    """The invalidation generation a job wire or persist payload was built under."""
    generation = wire.get(_INVALIDATION_GENERATION_KEY)
    if isinstance(generation, bool) or not isinstance(generation, int):
        raise TypeError(
            f"homeworld wire requires integer {_INVALIDATION_GENERATION_KEY}, "
            f"got {type(generation).__name__}"
        )
    return generation


def build_homeworld_baseline_job_wire(
    scope: ComputeScope,
    *,
    ctx: AnalyticQueryContext,
    **_kwargs: object,
) -> dict[str, Any]:
    """Assemble a job wire for baseline-only homeworld compute.

    Attaches the loaded turn and ``queryContext`` for the inline step (same
    process; not pool-safe).
    Orchestrator dependency outputs are not an input.
    """
    if scope.turn == WILDCARD or not isinstance(scope.turn, int):
        raise ValueError("homeworld baseline requires concrete turn")
    if scope.perspective == WILDCARD or not isinstance(scope.perspective, int):
        raise ValueError("homeworld baseline requires concrete perspective")

    export_scope = compute_scope_to_export_scope(scope)
    services = resolve_homeworld_services(ctx)
    generation = services.invalidation_generation()
    turn = ctx.load_turn(export_scope.turn)
    if turn is None:
        raise ValueError(f"stored turn {export_scope.turn} is required for homeworld baseline")

    return {
        "gameId": scope.game_id,
        "perspective": scope.perspective,
        "shellTurn": scope.turn,
        _TURN_KEY: turn,
        _INVALIDATION_GENERATION_KEY: generation,
        "analyticId": ANALYTIC_ID,
        _QUERY_CONTEXT_KEY: ctx,
    }


def run_homeworld_baseline(job_wire: dict[str, Any]) -> StepResult:
    """Compute baseline inference; durable write via PersistencePolicy.persist.

    A recompute produces ``gameState`` + ``floorAggregate`` wires and persists them
    before continuing into the refine profile step (``persist_then_continue``). A
    baseline that is already current was only read, so the step continues into
    refine with no payload and writes nothing.
    """
    turn = _loaded_turn(job_wire, step_kind=HOMEWORLD_BASELINE_STEP)
    if not is_homeworld_locator_available(turn.settings):
        return StepResult(outcome="complete", payload={"available": False})

    ctx = job_wire.get(_QUERY_CONTEXT_KEY)
    if not isinstance(ctx, AnalyticQueryContext):
        raise TypeError(
            "homeworld baseline job wire requires queryContext "
            f"(AnalyticQueryContext), got {type(ctx).__name__}"
        )

    result = compute_homeworld_baseline(ctx, shell_turn=turn)
    if not result.recomputed:
        return StepResult(outcome="continue")
    return StepResult(
        outcome="persist",
        persist_then_continue=True,
        payload={
            "available": True,
            "gameState": homeworld_locator_game_state_to_json(result.game_state),
            "floorAggregate": homeworld_evidence_aggregate_to_json(result.floor_aggregate),
            _INVALIDATION_GENERATION_KEY: _expected_generation(job_wire),
        },
    )


def build_homeworld_refine_job_wire(
    scope: ComputeScope,
    *,
    ctx: AnalyticQueryContext,
    **_kwargs: object,
) -> dict[str, Any]:
    """Assemble a refine job wire from the query context.

    Attaches the loaded turn and ``computeServices`` for the inline step (same
    process; not pool-safe).

    Prior-turn evidence is loaded from persistence. Orchestrator dependency
    outputs are not an input.
    """
    if scope.turn == WILDCARD or not isinstance(scope.turn, int):
        raise ValueError("homeworld refine requires concrete turn")
    if scope.perspective == WILDCARD or not isinstance(scope.perspective, int):
        raise ValueError("homeworld refine requires concrete perspective")

    export_scope = compute_scope_to_export_scope(scope)
    services = resolve_homeworld_services(ctx)
    generation = services.invalidation_generation()
    turn = ctx.load_turn(export_scope.turn)
    if turn is None:
        raise ValueError(f"stored turn {export_scope.turn} is required for homeworld refine")

    return {
        "gameId": scope.game_id,
        "perspective": scope.perspective,
        "shellTurn": scope.turn,
        _TURN_KEY: turn,
        _INVALIDATION_GENERATION_KEY: generation,
        "analyticId": ANALYTIC_ID,
        _COMPUTE_SERVICES_KEY: services,
    }


def run_homeworld_refine(job_wire: dict[str, Any]) -> StepResult:
    """Refine one turn of homeworld location evidence; persist via PersistencePolicy.

    Assumes prior-turn evidence exists via ``ENSURE_DEPENDENCIES`` DAG unwind.
    Outcome is ``persist`` only when the step computed; an aggregate it only
    read completes without a write-back.
    """
    turn = _loaded_turn(job_wire, step_kind=HOMEWORLD_REFINE_STEP)
    if not is_homeworld_locator_available(turn.settings):
        return StepResult(outcome="complete", payload={"available": False})

    services = job_wire.get(_COMPUTE_SERVICES_KEY)
    if not isinstance(services, HomeworldLocatorComputeServices):
        raise TypeError(
            "homeworld refine job wire requires computeServices "
            f"(HomeworldLocatorComputeServices), got {type(services).__name__}"
        )

    state = services.persistence.get_game_state(services.game_id)
    if state is None:
        raise ValidationError("homeworld refine requires game-global state")

    expected_generation = _expected_generation(job_wire)
    step = refine_homeworld_evidence_step(
        services,
        turn=turn,
        chain=services.evidence_chain(state.baseline_turn),
        expected_generation=expected_generation,
    )
    payload = {
        "available": True,
        "evidenceAggregate": homeworld_evidence_aggregate_to_json(step.aggregate),
        _INVALIDATION_GENERATION_KEY: expected_generation,
    }
    if not step.computed:
        return StepResult(outcome="complete", payload=payload)
    # Persist timing is owned by PersistencePolicy; record refine compute cost here.
    record_evidence_refine_step_report(services, turn=turn, step=step, persist_ms=0.0)
    return StepResult(outcome="persist", payload=payload)


class HomeworldLocatorPersistencePolicy:
    """Orchestrator persistence hooks for homeworld locator scopes."""

    def is_satisfied(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> bool:
        from api.analytics.homeworld_locator.exports import is_homeworld_export_ensure_satisfied

        export_scope = _export_scope_for_compute(scope)
        if export_scope is None:
            return False
        return is_homeworld_export_ensure_satisfied(ctx, export_scope)

    def satisfied_result_wire(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
    ) -> object | None:
        del ctx, scope
        return None

    def persist(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: object,
    ) -> None:
        """Save a refine aggregate, or a recomputed baseline in place of its old chain.

        The payload's ``invalidationGeneration`` is required. The save raises
        ``DiscardedWorkRefused`` once that generation moved, and the orchestrator
        re-queues the step. A baseline that replaced a stored chain moves the
        generation itself, so its step is re-queued after the save, finds the
        baseline current and goes on to refine.
        """
        if not isinstance(result_wire, dict):
            raise TypeError(
                f"homeworld persist result wire must be dict, got {type(result_wire).__name__}"
            )
        if result_wire.get("available") is False:
            return
        export_scope = _export_scope_for_compute(scope)
        if export_scope is None:
            return

        evidence_wire = result_wire.get("evidenceAggregate")
        if isinstance(evidence_wire, dict) and "gameState" not in result_wire:
            aggregate = homeworld_evidence_aggregate_from_json(evidence_wire)
            services = resolve_homeworld_services(ctx)
            services.persistence.put_evidence_aggregate(
                export_scope.game_id,
                export_scope.perspective,
                aggregate,
                expected_generation=_expected_generation(result_wire),
            )
            return

        game_state_wire = result_wire.get("gameState")
        floor_wire = result_wire.get("floorAggregate")
        if not isinstance(game_state_wire, dict):
            raise TypeError("homeworld persist result wire missing gameState object")
        if not isinstance(floor_wire, dict):
            raise TypeError("homeworld persist result wire missing floorAggregate object")

        services = resolve_homeworld_services(ctx)
        state = homeworld_locator_game_state_from_json(game_state_wire)
        floor = homeworld_evidence_aggregate_from_json(floor_wire)
        services.persistence.replace_baseline(
            export_scope.game_id,
            export_scope.perspective,
            state,
            floor,
            expected_generation=_expected_generation(result_wire),
        )

    def invalidation_generation(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> int:
        export_scope = _export_scope_for_compute(scope)
        if export_scope is None:
            return 0
        services = resolve_homeworld_services(ctx)
        return services.persistence.invalidation_generation(
            export_scope.game_id,
            export_scope.perspective,
        )

    def watch_evidence(self, ctx: AnalyticQueryContext, root_scope: ComputeScope) -> EvidenceWatch:
        """Watch the game-global state and the evidence aggregates of the root's perspective."""
        services = export_service_for(ctx, ANALYTIC_ID, HomeworldLocatorComputeServices)
        export_scope = _export_scope_for_compute(root_scope)
        if services is None or export_scope is None:
            return EMPTY_EVIDENCE_WATCH
        return services.persistence.evidence_losses.watch(
            (export_scope.game_id,),
            (export_scope.game_id, export_scope.perspective),
        )


def _export_scope_for_compute(scope: ComputeScope):
    from api.analytics.export_types import ExportScope

    if scope.turn == WILDCARD or not isinstance(scope.turn, int):
        return None
    if scope.perspective == WILDCARD or not isinstance(scope.perspective, int):
        return None
    return ExportScope(
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn=scope.turn,
        player_id=None,
    )


HOMEWORLD_PERSISTENCE_POLICY = HomeworldLocatorPersistencePolicy()
