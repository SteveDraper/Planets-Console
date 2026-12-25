"""Scores analytic integration for military score build inference."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from api.analytics.fleet.types import CounterpartyFleetLoader
from api.analytics.military_score_inference.actions import (
    DEFAULT_INFERENCE_TIME_LIMIT_SECONDS,
    ActionCatalog,
    build_inference_problem,
)
from api.analytics.military_score_inference.component_eligibility import (
    buildable_hull_ids_for_player,
    player_by_id,
)
from api.analytics.military_score_inference.constraints import (
    InferenceHardConstraints,
    observation_to_constraints_payload,
)
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.inference_accelerated import (
    accelerated_row,
    solve_accelerated_segments,
)
from api.analytics.military_score_inference.inference_admission import (
    admission_skip_api_payload,
    admission_skip_for_status,
)
from api.analytics.military_score_inference.inference_api_payload import (
    STATUS_NO_PRIOR_TURN,
    STATUS_SOLVER_ERROR,
    inference_api_payload,
    inference_result_to_api_payload,
)
from api.analytics.military_score_inference.inference_path import (
    AcceleratedBackfillPath,
    AcceleratedPath,
    AcceleratedSplitPath,
    NoPriorTurnPath,
    PolicyLadderPath,
    resolve_inference_path,
)
from api.analytics.military_score_inference.inference_target import (
    ScoreboardTurnLoader,
    is_after_ship_limit,
)
from api.analytics.military_score_inference.military_sat_admission import (
    military_sat_admission_from_turn,
    military_sat_refusal_from_pairing,
)
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceProblem,
    InferenceResult,
)
from api.analytics.military_score_inference.policy_ladder import solve_with_policy_ladder
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    UNAVAILABLE_PRIOR_FLEET,
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
    fleet_torp_input_status_diagnostics,
)
from api.analytics.military_score_inference.public_scoreboard_pairing import departure_receivers
from api.analytics.military_score_inference.solver import (
    solve_inference_problem,
)
from api.models.game import TurnInfo
from api.models.player import Score

__all__ = [
    "is_after_ship_limit",
    "run_inference_with_artifacts",
]


@dataclass(frozen=True)
class SolvedRun:
    """An inference run that solved: its payload, observation and catalog for re-checks."""

    payload: dict[str, object]
    observation: InferenceObservation
    catalog: ActionCatalog | None


@dataclass(frozen=True)
class SkippedRun:
    """An inference run skipped as ``no_prior_turn``: the row had nothing to infer."""

    payload: dict[str, object]


InferenceRun = SolvedRun | SkippedRun


def catalog_to_actions_payload(
    catalog: ActionCatalog,
    *,
    turn: TurnInfo | None = None,
    observation: InferenceObservation | None = None,
) -> dict[str, object]:
    """Serialize the bounded action catalog for diagnostics."""
    payload: dict[str, object] = {
        "catalogSize": catalog.catalog_size,
        "aggregateActionCount": len(catalog.aggregate_actions),
        "shipBuildComboCount": len(catalog.ship_build_combos),
        "policyStepId": catalog.policy_step_id,
        "policyStepIndex": catalog.policy_step_index,
        "actions": [
            {
                "id": action.id,
                "label": action.label,
                "scoreDelta2x": action.score_delta_2x,
                "warshipDelta": action.warship_delta,
                "freighterDelta": action.freighter_delta,
                "priorityPointDelta": action.priority_point_delta,
                "buildSlotUsage": action.build_slot_usage,
                "lowerBound": action.lower_bound,
                "upperBound": action.upper_bound,
            }
            for action in catalog.aggregate_actions
        ],
        "shipBuildCombos": [
            {
                "comboId": combo.combo_id,
                "label": combo.labels[0],
                "hullId": combo.hull_id,
                "engineId": combo.engine_id,
                "beamId": combo.beam_id,
                "torpId": combo.torp_id,
                "beamCount": combo.beam_count,
                "launcherCount": combo.launcher_count,
                "upperBound": combo.upper_bound,
                "scoreDelta2x": combo.score_delta_2x,
            }
            for combo in catalog.ship_build_combos
        ],
    }
    if turn is not None and observation is not None:
        buildable_hull_ids = buildable_hull_ids_for_player(turn, observation.player_id)
        hulls_by_id = {hull.id: hull for hull in turn.hulls}
        buildable_starship_hull_ids = sorted(
            hull_id for hull_id in buildable_hull_ids if hull_id in hulls_by_id
        )
        payload["meta"] = {
            "buildableHullIds": sorted(buildable_hull_ids),
            "buildableStarshipHullIds": buildable_starship_hull_ids,
            "buildableHullIdsMissingFromCatalog": sorted(
                hull_id for hull_id in buildable_hull_ids if hull_id not in hulls_by_id
            ),
            "shipBuildComboIds": [combo.combo_id for combo in catalog.ship_build_combos],
        }
    return payload


def build_inference_solver_diagnostics(
    *,
    turn: int,
    observation: InferenceObservation | None = None,
    problem: InferenceProblem | None = None,
    catalog: ActionCatalog | None = None,
    turn_info: TurnInfo | None = None,
    solver: dict[str, object] | None = None,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    """Structured solver diagnostics for the diagnostics panel.

    Solver-owned keys (ranking heuristics, diversity caps, bin indicators, etc.)
    must come from ``solver`` -- typically ``InferenceResult.diagnostics`` plus
    status. This function adds analytic-level context (constraints display,
    catalog snapshot, turn metadata) without recomputing solver diagnostics.
    """
    solver_data = solver or {}
    diversity_caps_applied = solver_data.get("diversityCapsApplied")
    if not isinstance(diversity_caps_applied, list):
        diversity_caps_applied = None

    payload: dict[str, object] = {"turn": turn}
    if observation is not None:
        hard_constraints = (
            InferenceHardConstraints.from_problem(problem)
            if problem is not None
            else InferenceHardConstraints()
        )
        aggregate_action_ids = (
            frozenset(action.id for action in problem.aggregate_actions)
            if problem is not None
            else None
        )
        payload["constraints"] = observation_to_constraints_payload(
            observation,
            hard_constraints=hard_constraints,
            aggregate_action_ids=aggregate_action_ids,
            diversity_caps_applied=diversity_caps_applied,
        )
    if catalog is not None:
        payload["actionCatalog"] = catalog_to_actions_payload(
            catalog,
            turn=turn_info,
            observation=observation,
        )
        payload.update(catalog.diagnostics())
    ranking_heuristics = solver_data.get("rankingHeuristics")
    if isinstance(ranking_heuristics, dict):
        payload["rankingHeuristics"] = ranking_heuristics
    if solver is not None:
        payload["solver"] = {
            key: value
            for key, value in solver_data.items()
            if key not in ("rankingHeuristics", "diversityCapsApplied")
        }
    if extra:
        payload.update(extra)
    return payload


def _no_prior_turn_inference_run() -> SkippedRun:
    return SkippedRun(
        payload=admission_skip_api_payload(admission_skip_for_status(STATUS_NO_PRIOR_TURN)),
    )


_SolveOutcome = tuple[
    InferenceResult,
    ActionCatalog | None,
    InferenceProblem | None,
    list[str],
    list[dict[str, object]],
]


def _run_corpus_prebuilt_inference(
    resolved_observation: InferenceObservation,
    catalog: ActionCatalog,
    *,
    turn: TurnInfo | None = None,
    prior_fleet: PriorTurnFleetTorpResolution | None = None,
) -> _SolveOutcome:
    race_id = None
    receivers = None
    if turn is not None:
        row_prior_fleet = UNAVAILABLE_PRIOR_FLEET if prior_fleet is None else prior_fleet
        admission, pairing, idle_dock = military_sat_admission_from_turn(
            resolved_observation, turn, row_prior_fleet.records
        )
        if admission.refusal_reason is not None:
            refusal = military_sat_refusal_from_pairing(
                resolved_observation,
                pairing,
                idle_dock,
                turn,
                row_prior_fleet.known_records,
                refusal_reason=admission.refusal_reason,
            )
            return refusal, None, None, [], []
        race_id = player_by_id(turn, resolved_observation.player_id).raceid
        receivers = departure_receivers(pairing)
    problem = build_inference_problem(resolved_observation, catalog, race_id=race_id)
    result = replace(
        solve_inference_problem(problem),
        departure_receivers=receivers,
        donor_ledgers=catalog.donor_ledgers,
    )
    return result, catalog, problem, [catalog.policy_step_id], []


def _isolate_solver_failure(
    solve_row: Callable[[], SolvedRun],
    turn: TurnInfo,
    row_observation: InferenceObservation,
    *,
    catalog: ActionCatalog | None,
    prior_fleet: PriorTurnFleetTorpResolution | None,
) -> SolvedRun:
    """Solve one row; a failure becomes that row's ``solver_error`` run.

    ``catalog`` is the one the row was given to solve with, if any. The failed run reports it.
    """
    try:
        return solve_row()
    except Exception as exc:
        return SolvedRun(
            payload=inference_api_payload(
                InferenceResult(status=STATUS_SOLVER_ERROR, solutions=(), diagnostics={}),
                summary="Build inference failed",
                diagnostics=build_inference_solver_diagnostics(
                    turn=turn.settings.turn,
                    observation=row_observation,
                    catalog=catalog,
                    turn_info=turn,
                    extra={"error": str(exc), **fleet_torp_input_status_diagnostics(prior_fleet)},
                ),
            ),
            observation=row_observation,
            catalog=catalog,
        )


def _run_solver_inference_path(
    solve: Callable[[], _SolveOutcome],
    turn: TurnInfo,
    resolved_observation: InferenceObservation,
    *,
    catalog: ActionCatalog | None,
    resolved_mask: ResolvedHullCatalogMask | None = None,
    prior_fleet: PriorTurnFleetTorpResolution | None = None,
) -> SolvedRun:
    """Solve once and shape the run; ``catalog`` is the one a solver error reports."""

    def solve_row() -> SolvedRun:
        result, solve_catalog, problem, policy_steps_attempted, step_diagnostics = solve()
        return SolvedRun(
            payload=inference_result_to_api_payload(
                result,
                solve_catalog,
                resolved_observation,
                turn,
                problem,
                policy_steps_attempted=policy_steps_attempted,
                step_diagnostics=step_diagnostics,
                extra_diagnostics=fleet_torp_input_status_diagnostics(prior_fleet),
                resolved_mask=resolved_mask,
            ),
            observation=resolved_observation,
            catalog=solve_catalog,
        )

    return _isolate_solver_failure(
        solve_row, turn, resolved_observation, catalog=catalog, prior_fleet=prior_fleet
    )


def run_inference_with_artifacts(
    score: Score,
    turn: TurnInfo,
    *,
    observation: InferenceObservation | None = None,
    catalog: ActionCatalog | None = None,
    load_scoreboard_turn: ScoreboardTurnLoader | None = None,
    resolved_mask: ResolvedHullCatalogMask | None = None,
    prior_fleet: PriorTurnFleetTorpResolution | None = None,
    load_counterparty_fleet: CounterpartyFleetLoader | None = None,
    time_limit_seconds: float | None = DEFAULT_INFERENCE_TIME_LIMIT_SECONDS,
) -> InferenceRun:
    """Run inference once: a solved run carries the observation and catalog for re-checks.

    The path is resolved before any observation is built, so a row with no prior host
    turn to infer is a ``SkippedRun``. When ``observation`` and ``catalog`` are
    supplied (e.g. corpus harness), they are reused for solving and returned unchanged
    so constraint re-check uses the same catalog instance as coverage evaluation.

    Only a policy-ladder row uses ``load_counterparty_fleet``. Accelerated segments
    solve other turns than the one it reads for, and a supplied catalog is solved as it is.
    """
    resolution = resolve_inference_path(
        score,
        turn,
        load_scoreboard_turn=load_scoreboard_turn,
    )
    match resolution:
        case NoPriorTurnPath():
            return _no_prior_turn_inference_run()
        case AcceleratedSplitPath() | PolicyLadderPath() if catalog is not None:
            corpus_observation = (
                observation if observation is not None else resolution.row_observation(score, turn)
            )
            return _run_solver_inference_path(
                lambda: _run_corpus_prebuilt_inference(
                    corpus_observation,
                    catalog,
                    turn=turn,
                    prior_fleet=prior_fleet,
                ),
                turn,
                corpus_observation,
                catalog=catalog,
                resolved_mask=resolved_mask,
                prior_fleet=prior_fleet,
            )
        case AcceleratedBackfillPath() | AcceleratedSplitPath():
            return _run_accelerated_inference(
                score,
                turn,
                resolution,
                resolved_mask=resolved_mask,
                prior_fleet=prior_fleet,
            )
        case PolicyLadderPath():
            ladder_observation = (
                observation if observation is not None else resolution.row_observation(score, turn)
            )
            return _run_solver_inference_path(
                lambda: solve_with_policy_ladder(
                    ladder_observation,
                    turn,
                    resolved_mask=resolved_mask,
                    prior_fleet=prior_fleet,
                    load_counterparty_fleet=load_counterparty_fleet,
                    time_limit_seconds=time_limit_seconds,
                ),
                turn,
                ladder_observation,
                catalog=None,
                resolved_mask=resolved_mask,
                prior_fleet=prior_fleet,
            )


def _run_accelerated_inference(
    score: Score,
    turn: TurnInfo,
    path: AcceleratedPath,
    *,
    resolved_mask: ResolvedHullCatalogMask | None = None,
    prior_fleet: PriorTurnFleetTorpResolution | None = None,
) -> SolvedRun:
    """Solve every segment of the path's split and show the row's own one.

    A failure in any segment fails the whole row.
    """

    def solve_row() -> SolvedRun:
        segment_solves = solve_accelerated_segments(
            *path.solve_row(score, turn),
            path.segments,
            resolved_mask=resolved_mask,
            prior_fleet=prior_fleet,
        )
        row = accelerated_row(
            path,
            score,
            turn,
            segment_solves,
            prior_fleet=prior_fleet,
            resolved_mask=resolved_mask,
        )
        return SolvedRun(payload=row.payload, observation=row.observation, catalog=row.catalog)

    return _isolate_solver_failure(
        solve_row,
        turn,
        path.row_observation(score, turn),
        catalog=None,
        prior_fleet=prior_fleet,
    )


def infer_military_score_build(score: Score, turn: TurnInfo) -> dict[str, object]:
    """Run build inference for one scoreboard row, isolating failures to that row."""
    return run_inference_with_artifacts(score, turn).payload
