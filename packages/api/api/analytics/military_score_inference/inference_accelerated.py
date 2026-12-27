"""Accelerated-start segment execution and the row built from the segments.

Batch JSON (``solve_accelerated_segments``) runs a full policy ladder per segment, on a
share of the row's time limit or on a search effort level's limits. SPA streaming runs one
tier job at a time via the inference row scheduler and ``InferenceStreamOrchestration``;
segments chain without a row time cap. Both then build the row with ``accelerated_row``.

Each segment is judged alone. A refused segment is a result like any other, so solving
goes on to the next one, and a row shows the status and product of its own host turn only.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from api.analytics.military_score_inference.accelerated_segment_result import (
    AcceleratedSegmentResult,
)
from api.analytics.military_score_inference.accelerated_window_fleet import (
    prior_fleet_for_segment,
)
from api.analytics.military_score_inference.actions import (
    DEFAULT_INFERENCE_TIME_LIMIT_SECONDS,
    ActionCatalog,
)
from api.analytics.military_score_inference.host_turn_targets import (
    functional_host_turn_target_from_segment_payload,
    host_turn_functional_target_to_wire_dict,
)
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.inference_admission import (
    admission_skip_api_payload,
    admission_skip_for_status,
)
from api.analytics.military_score_inference.inference_api_payload import (
    STATUS_NO_PRIOR_TURN,
    apply_product_payload_fields,
    format_inference_summary,
    inference_api_payload,
    inference_result_to_api_payload,
    product_payload_from_solve,
    result_solutions_payload,
)
from api.analytics.military_score_inference.inference_cancel import InferenceCancelToken
from api.analytics.military_score_inference.inference_path import (
    AcceleratedBackfillPath,
    AcceleratedPath,
    AcceleratedSplitPath,
)
from api.analytics.military_score_inference.inference_target import (
    observation_from_accelerated_segment,
)
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceResult,
    InferenceSolution,
)
from api.analytics.military_score_inference.policy_ladder import solve_with_policy_ladder
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
    fleet_torp_input_status_diagnostics,
)
from api.analytics.military_score_inference.search_effort import SearchEffortLevel
from api.analytics.military_score_inference.solver import (
    STATUS_INVALID_PROBLEM,
)
from api.concepts.accelerated_scoreboard_split import (
    AcceleratedInferenceSegment,
)
from api.models.game import TurnInfo
from api.models.player import Score


@dataclass(frozen=True)
class AcceleratedRow:
    """One accelerated row as batch and stream both show it.

    ``observation`` and ``catalog`` are the shown segment's, for re-checks.
    """

    result: InferenceResult
    payload: dict[str, object]
    observation: InferenceObservation
    catalog: ActionCatalog | None


def run_accelerated_segment_policy_ladder(
    score: Score,
    turn: TurnInfo,
    segment: AcceleratedInferenceSegment,
    *,
    max_solutions: int,
    time_limit_seconds: float | None,
    search_effort_level: SearchEffortLevel | None = None,
    cancel_token: InferenceCancelToken | None = None,
    on_admitted: Callable[[InferenceSolution], None] | None = None,
    resolved_mask: ResolvedHullCatalogMask | None = None,
    prior_fleet: PriorTurnFleetTorpResolution | None = None,
) -> AcceleratedSegmentResult:
    """Run the policy ladder for one accelerated segment."""
    observation = observation_from_accelerated_segment(score, turn, segment)
    result, catalog, problem, policy_steps_attempted, step_diagnostics = solve_with_policy_ladder(
        observation,
        turn,
        max_solutions=max_solutions,
        time_limit_seconds=time_limit_seconds,
        search_effort_level=search_effort_level,
        cancel_token=cancel_token,
        on_admitted=on_admitted,
        resolved_mask=resolved_mask,
        prior_fleet=prior_fleet,
    )
    return AcceleratedSegmentResult(
        segment=segment,
        observation=observation,
        result=result,
        catalog=catalog,
        problem=problem,
        policy_steps_attempted=policy_steps_attempted,
        step_diagnostics=step_diagnostics,
    )


def solve_accelerated_segments(
    score: Score,
    turn: TurnInfo,
    segments: tuple[AcceleratedInferenceSegment, ...],
    *,
    time_limit_seconds: float | None = DEFAULT_INFERENCE_TIME_LIMIT_SECONDS,
    search_effort_level: SearchEffortLevel | None = None,
    resolved_mask: ResolvedHullCatalogMask | None = None,
    prior_fleet: PriorTurnFleetTorpResolution | None = None,
) -> tuple[AcceleratedSegmentResult, ...]:
    """Solve the accel window, then the reported host turn with the window's ships as evidence.

    Each segment solves with the prior fleet ``prior_fleet_for_segment`` gives it. The
    segments share ``time_limit_seconds`` equally. With a ``search_effort_level`` they
    share nothing: each one's ladder has the whole limits of that level, as on a live row.
    """
    segment_time_limit = None if time_limit_seconds is None else time_limit_seconds / len(segments)
    segment_solves: list[AcceleratedSegmentResult] = []
    for segment in segments:
        segment_solves.append(
            run_accelerated_segment_policy_ladder(
                score,
                turn,
                segment,
                max_solutions=20,
                time_limit_seconds=segment_time_limit,
                search_effort_level=search_effort_level,
                resolved_mask=resolved_mask,
                prior_fleet=prior_fleet_for_segment(prior_fleet, segment_solves, solve_turn=turn),
            )
        )
    return tuple(segment_solves)


def build_accelerated_segment_payload(
    solved: AcceleratedSegmentResult,
    solve_turn: TurnInfo,
    *,
    resolved_mask: ResolvedHullCatalogMask | None = None,
) -> dict[str, object]:
    """Shape one accelerated segment solve into the diagnostics segment payload.

    Its solutions and product fields are the ones a row showing this segment has.
    """
    segment, result = solved.segment, solved.result
    payload: dict[str, object] = {
        "segmentId": segment.segment_id,
        "hostTurn": segment.host_turn,
        "status": result.status,
        "solutionCount": len(result.solutions),
        "militaryDelta2x": segment.military_delta_2x,
        "warshipDelta": segment.warship_delta,
        "freighterDelta": segment.freighter_delta,
        "policyStepsAttempted": solved.policy_steps_attempted,
        "policyStepAttempts": solved.step_diagnostics,
        "solutions": result_solutions_payload(result, solved.observation, solved.catalog),
    }
    return apply_product_payload_fields(
        payload,
        product_payload_from_solve(
            result, solved.catalog, solved.observation, solve_turn, resolved_mask=resolved_mask
        ),
    )


def row_segment_solve(
    path: AcceleratedPath, segment_solves: Sequence[AcceleratedSegmentResult]
) -> AcceleratedSegmentResult | None:
    """The solve a row shows. None until that segment finishes, or when it never ran."""
    return next((solved for solved in segment_solves if solved.segment == path.row_segment), None)


def accelerated_row(
    path: AcceleratedPath,
    score: Score,
    turn: TurnInfo,
    segment_solves: Sequence[AcceleratedSegmentResult],
    *,
    prior_fleet: PriorTurnFleetTorpResolution | None,
    resolved_mask: ResolvedHullCatalogMask | None = None,
) -> AcceleratedRow:
    """Build the row ``score`` on ``turn`` shows, with every solved segment as a target.

    ``prior_fleet`` is the row's own, not the one ``prior_fleet_for_segment`` gave a
    segment; the row reports its input status.
    """
    _, solve_turn = path.solve_row(score, turn)
    segment_payloads = [
        build_accelerated_segment_payload(solved, solve_turn, resolved_mask=resolved_mask)
        for solved in segment_solves
    ]
    shown = row_segment_solve(path, segment_solves)
    if shown is None:
        return _row_without_its_segment(path, score, turn, segment_payloads, prior_fleet)

    match path:
        case AcceleratedSplitPath():
            path_diagnostics: dict[str, object] = {}
        case AcceleratedBackfillPath(source=source):
            path_diagnostics = {
                "accelerated_backfill": True,
                "accelerated_backfill_source_turn": source.source_turn_number,
                "accelerated_backfill_host_turn": shown.segment.host_turn,
                "accelerated_backfill_segment_id": shown.segment.segment_id,
            }
    segment_diagnostics = {"accelerated_segments": segment_payloads}
    result = replace(shown.result, diagnostics={**shown.result.diagnostics, **segment_diagnostics})
    observation = replace(shown.observation, turn=turn.settings.turn)
    payload = inference_result_to_api_payload(
        result,
        shown.catalog,
        observation,
        solve_turn,
        shown.problem,
        policy_steps_attempted=shown.policy_steps_attempted,
        step_diagnostics=shown.step_diagnostics,
        extra_diagnostics={
            **path_diagnostics,
            **segment_diagnostics,
            **fleet_torp_input_status_diagnostics(prior_fleet),
        },
        resolved_mask=resolved_mask,
    )
    payload["hostTurnTargets"] = [
        host_turn_functional_target_to_wire_dict(
            functional_host_turn_target_from_segment_payload(segment_payload)
        )
        for segment_payload in segment_payloads
    ]
    return AcceleratedRow(result, payload, observation, shown.catalog)


def _row_without_its_segment(
    path: AcceleratedPath,
    score: Score,
    turn: TurnInfo,
    segment_payloads: list[dict[str, object]],
    prior_fleet: PriorTurnFleetTorpResolution | None,
) -> AcceleratedRow:
    from api.analytics.military_score_inference.analytic import (
        build_inference_solver_diagnostics,
    )

    observation = path.row_observation(score, turn)
    match path:
        case AcceleratedBackfillPath():
            skip = admission_skip_for_status(STATUS_NO_PRIOR_TURN)
            result = InferenceResult(status=skip.status, solutions=(), diagnostics={})
            payload = admission_skip_api_payload(skip)
        case AcceleratedSplitPath():
            reason = "accelerated_split_missing_reported_segment"
            result = InferenceResult(
                status=STATUS_INVALID_PROBLEM,
                solutions=(),
                diagnostics=build_inference_solver_diagnostics(
                    turn=turn.settings.turn,
                    observation=observation,
                    turn_info=turn,
                    extra={
                        "reason": reason,
                        "accelerated_segments": segment_payloads,
                        **fleet_torp_input_status_diagnostics(prior_fleet),
                    },
                ),
            )
            payload = inference_api_payload(
                result,
                summary=format_inference_summary(result),
                diagnostics=result.diagnostics,
            )
    return AcceleratedRow(result, payload, observation, None)
