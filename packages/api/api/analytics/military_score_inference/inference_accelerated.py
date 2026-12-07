"""Accelerated-start segment execution and stream terminal row builders.

Batch JSON (``run_accelerated_split_inference``) runs a full policy ladder per segment
with a per-case time budget. SPA streaming runs one tier job at a time via the inference
row scheduler and ``InferenceStreamOrchestration``; segments chain without a row time cap.
Both paths share segment payload builders and terminal status aggregation here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from api.analytics.fleet.types import FleetShipRecord
from api.analytics.military_score_inference.actions import (
    DEFAULT_INFERENCE_TIME_LIMIT_SECONDS,
    ActionCatalog,
)
from api.analytics.military_score_inference.fleet_torp_overlay import FleetTorpOverlay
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
    STATUS_UNCHARACTERIZED_ROSTER,
    _serialize_solution_with_arithmetic,
    apply_product_payload_fields,
    inference_api_payload,
    inference_result_to_api_payload,
    product_payload_from_result,
)
from api.analytics.military_score_inference.inference_cancel import InferenceCancelToken
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.inference_target import (
    build_inference_observation,
    observation_from_accelerated_segment,
)
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceProblem,
    InferenceResult,
    InferenceSolution,
)
from api.analytics.military_score_inference.policy_ladder import solve_with_policy_ladder
from api.analytics.military_score_inference.row_complete_factory import (
    row_complete_wire_payload_from_api_payload,
)
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_INVALID_PROBLEM,
    STATUS_NO_EXACT_SOLUTION,
    STATUS_TIME_LIMITED,
)
from api.concepts.accelerated_scoreboard_split import (
    AcceleratedInferenceSegment,
    first_reliable_row_deltas,
)
from api.models.game import TurnInfo
from api.models.player import Score

AcceleratedSegmentArtifacts = tuple[InferenceObservation, ActionCatalog | None]


def payload_with_host_turn_targets(
    payload: dict[str, object],
    segment_payloads: list[dict[str, object]],
) -> dict[str, object]:
    if not segment_payloads:
        return payload
    return {
        **payload,
        "hostTurnTargets": [
            host_turn_functional_target_to_wire_dict(
                functional_host_turn_target_from_segment_payload(segment),
            )
            for segment in segment_payloads
        ],
    }


@dataclass(frozen=True)
class AcceleratedSegmentResult:
    """Policy-ladder outcome for one accelerated inference segment."""

    segment: AcceleratedInferenceSegment
    observation: InferenceObservation
    result: InferenceResult
    catalog: ActionCatalog | None
    problem: InferenceProblem | None
    policy_steps_attempted: list[str]
    step_diagnostics: list[dict[str, object]]
    payload: dict[str, object] | None = None


def run_accelerated_segment_policy_ladder(
    score: Score,
    turn: TurnInfo,
    segment: AcceleratedInferenceSegment,
    *,
    max_solutions: int,
    time_limit_seconds: float | None,
    cancel_token: InferenceCancelToken | None = None,
    on_admitted: Callable[[InferenceSolution], None] | None = None,
    resolved_mask: ResolvedHullCatalogMask | None = None,
    fleet_torp_overlay: FleetTorpOverlay | None = None,
    prior_fleet_max_tech_by_axis: dict[str, int] | None = None,
    prior_fleet_records: tuple[FleetShipRecord, ...] = (),
) -> AcceleratedSegmentResult:
    """Run the policy ladder for one accelerated segment."""
    observation = observation_from_accelerated_segment(score, turn, segment)
    resolved_time_limit = (
        time_limit_seconds
        if time_limit_seconds is not None
        else DEFAULT_INFERENCE_TIME_LIMIT_SECONDS
    )
    result, catalog, problem, policy_steps_attempted, step_diagnostics = solve_with_policy_ladder(
        observation,
        turn,
        max_solutions=max_solutions,
        time_limit_seconds=resolved_time_limit,
        cancel_token=cancel_token,
        on_admitted=on_admitted,
        resolved_mask=resolved_mask,
        fleet_torp_overlay=fleet_torp_overlay,
        prior_fleet_max_tech_by_axis=prior_fleet_max_tech_by_axis,
        prior_fleet_records=prior_fleet_records,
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


def build_accelerated_segment_payload(
    segment: AcceleratedInferenceSegment,
    segment_observation: InferenceObservation,
    result: InferenceResult,
    catalog: ActionCatalog | None,
    *,
    policy_steps_attempted: list[str],
    step_diagnostics: list[dict[str, object]],
) -> dict[str, object]:
    """Shape one accelerated segment solve into the diagnostics segment payload."""
    payload: dict[str, object] = {
        "segmentId": segment.segment_id,
        "hostTurn": segment.host_turn,
        "status": result.status,
        "solutionCount": len(result.solutions),
        "militaryDelta2x": segment.military_delta_2x,
        "warshipDelta": segment.warship_delta,
        "freighterDelta": segment.freighter_delta,
        "policyStepsAttempted": policy_steps_attempted,
        "policyStepAttempts": step_diagnostics,
        "solutions": (
            [
                _serialize_solution_with_arithmetic(
                    segment_observation,
                    catalog,
                    solution,
                )
                for solution in result.solutions
            ]
            if catalog is not None
            else []
        ),
    }
    return apply_product_payload_fields(
        payload,
        product_payload_from_result(result, leftover=segment.military_delta_2x),
    )


def accelerated_split_status(
    segment_payloads: list[dict[str, object]],
    combined_time_limited: bool,
) -> str:
    statuses = [
        payload["status"] for payload in segment_payloads if isinstance(payload["status"], str)
    ]
    if any(status == STATUS_NO_EXACT_SOLUTION for status in statuses):
        return STATUS_NO_EXACT_SOLUTION
    if any(status == STATUS_INVALID_PROBLEM for status in statuses):
        return STATUS_INVALID_PROBLEM
    if combined_time_limited or any(status == STATUS_TIME_LIMITED for status in statuses):
        return STATUS_TIME_LIMITED
    if any(status == STATUS_UNCHARACTERIZED_ROSTER for status in statuses):
        return STATUS_UNCHARACTERIZED_ROSTER
    return STATUS_EXACT


def _accelerated_split_result(
    overall_status: str,
    reported: InferenceResult,
    segment_payloads: list[dict[str, object]],
) -> InferenceResult:
    return InferenceResult(
        status=overall_status,
        solutions=reported.solutions,
        diagnostics={
            **reported.diagnostics,
            "accelerated_segments": segment_payloads,
        },
        placeholders=reported.placeholders,
        placeholder_departures=reported.placeholder_departures,
        leftover=reported.leftover,
        lattice_signatures=reported.lattice_signatures,
        departure_pins=reported.departure_pins,
    )


def accelerated_split_missing_reported_segment_result(
    score: Score,
    turn: TurnInfo,
    *,
    segment_payloads: list[dict[str, object]],
    segment_artifacts: dict[int, AcceleratedSegmentArtifacts],
) -> tuple[
    dict[str, object],
    InferenceObservation,
    ActionCatalog | None,
    dict[int, AcceleratedSegmentArtifacts],
]:
    from api.analytics.military_score_inference.analytic import (
        build_inference_solver_diagnostics,
    )

    reason = "accelerated_split_missing_reported_segment"
    fallback_observation = build_inference_observation(
        score, turn, first_reliable_row_deltas(score, turn)
    )
    return (
        inference_api_payload(
            status=STATUS_INVALID_PROBLEM,
            summary=f"Invalid inference problem: {reason}",
            solutions=(),
            diagnostics=build_inference_solver_diagnostics(
                turn=turn.settings.turn,
                observation=fallback_observation,
                turn_info=turn,
                extra={
                    "reason": reason,
                    "accelerated_segments": segment_payloads,
                },
            ),
        ),
        fallback_observation,
        None,
        segment_artifacts,
    )


def run_accelerated_split_inference(
    score: Score,
    turn: TurnInfo,
    segments: tuple[AcceleratedInferenceSegment, ...],
    *,
    time_limit_seconds: float = DEFAULT_INFERENCE_TIME_LIMIT_SECONDS,
    resolved_mask: ResolvedHullCatalogMask | None = None,
    fleet_torp_overlay: FleetTorpOverlay | None = None,
    prior_fleet_max_tech_by_axis: dict[str, int] | None = None,
    prior_fleet_records: tuple[FleetShipRecord, ...] = (),
) -> tuple[
    dict[str, object],
    InferenceObservation,
    ActionCatalog | None,
    dict[int, AcceleratedSegmentArtifacts],
]:
    """Solve accel-window and reported-host-turn targets independently."""
    segment_count = len(segments)
    per_segment_time = time_limit_seconds / segment_count

    segment_payloads: list[dict[str, object]] = []
    segment_artifacts: dict[int, AcceleratedSegmentArtifacts] = {}
    reported_observation: InferenceObservation | None = None
    reported_catalog: ActionCatalog | None = None
    reported_problem: InferenceProblem | None = None
    reported_result: InferenceResult | None = None
    reported_policy_steps: list[str] = []
    reported_step_diagnostics: list[dict[str, object]] = []
    combined_time_limited = False

    for segment in segments:
        ladder_result = run_accelerated_segment_policy_ladder(
            score,
            turn,
            segment,
            max_solutions=20,
            time_limit_seconds=per_segment_time,
            resolved_mask=resolved_mask,
            fleet_torp_overlay=fleet_torp_overlay,
            prior_fleet_max_tech_by_axis=prior_fleet_max_tech_by_axis,
            prior_fleet_records=prior_fleet_records,
        )
        if segment.is_streaming_target:
            reported_observation = ladder_result.observation
            reported_catalog = ladder_result.catalog
            reported_problem = ladder_result.problem
            reported_result = ladder_result.result
            reported_policy_steps = ladder_result.policy_steps_attempted
            reported_step_diagnostics = ladder_result.step_diagnostics
        if ladder_result.result.status == STATUS_TIME_LIMITED:
            combined_time_limited = True

        segment_artifacts[segment.host_turn] = (
            ladder_result.observation,
            ladder_result.catalog,
        )
        segment_payloads.append(
            build_accelerated_segment_payload(
                segment,
                ladder_result.observation,
                ladder_result.result,
                ladder_result.catalog,
                policy_steps_attempted=ladder_result.policy_steps_attempted,
                step_diagnostics=ladder_result.step_diagnostics,
            )
        )

    if (
        reported_observation is None
        or reported_catalog is None
        or reported_problem is None
        or reported_result is None
    ):
        return accelerated_split_missing_reported_segment_result(
            score,
            turn,
            segment_payloads=segment_payloads,
            segment_artifacts=segment_artifacts,
        )

    overall_status = accelerated_split_status(segment_payloads, combined_time_limited)
    primary_result = _accelerated_split_result(overall_status, reported_result, segment_payloads)

    return (
        payload_with_host_turn_targets(
            inference_result_to_api_payload(
                primary_result,
                reported_catalog,
                reported_observation,
                turn,
                reported_problem,
                policy_steps_attempted=reported_policy_steps,
                step_diagnostics=reported_step_diagnostics,
                extra_diagnostics={"accelerated_segments": segment_payloads},
                resolved_mask=resolved_mask,
            ),
            segment_payloads,
        ),
        reported_observation,
        reported_catalog,
        segment_artifacts,
    )


def build_accelerated_split_stream_row_complete(
    score: Score,
    turn: TurnInfo,
    *,
    segment_solves: tuple[AcceleratedSegmentResult, ...],
    combined_time_limited: bool,
    resolved_mask: ResolvedHullCatalogMask | None = None,
) -> RowComplete:
    """Build terminal stream state for an accelerated split row."""
    segment_payloads = [
        segment.payload for segment in segment_solves if segment.payload is not None
    ]
    reported = next(
        (segment for segment in segment_solves if segment.segment.is_streaming_target),
        None,
    )
    if reported is None or reported.catalog is None or reported.problem is None:
        missing = accelerated_split_missing_reported_segment_result(
            score,
            turn,
            segment_payloads=segment_payloads,
            segment_artifacts={
                segment.segment.host_turn: (segment.observation, segment.catalog)
                for segment in segment_solves
            },
        )
        missing_payload, _, _, _ = missing
        return RowComplete(
            result=InferenceResult(
                status=str(missing_payload.get("status", STATUS_INVALID_PROBLEM)),
                solutions=(),
                diagnostics=(
                    missing_payload.get("diagnostics")
                    if isinstance(missing_payload.get("diagnostics"), dict)
                    else {"reason": "accelerated_split_missing_reported_segment"}
                ),
            ),
            wire_payload=row_complete_wire_payload_from_api_payload(missing_payload),
        )

    overall_status = accelerated_split_status(segment_payloads, combined_time_limited)
    result = _accelerated_split_result(overall_status, reported.result, segment_payloads)
    api_payload = payload_with_host_turn_targets(
        inference_result_to_api_payload(
            result,
            reported.catalog,
            reported.observation,
            turn,
            reported.problem,
            policy_steps_attempted=reported.policy_steps_attempted,
            step_diagnostics=reported.step_diagnostics,
            extra_diagnostics={"accelerated_segments": segment_payloads},
            resolved_mask=resolved_mask,
        ),
        segment_payloads,
    )
    return RowComplete(
        result=result,
        wire_payload=row_complete_wire_payload_from_api_payload(api_payload),
    )


def build_accelerated_backfill_stream_row_complete(
    row_score: Score,
    row_turn: TurnInfo,
    *,
    target_host_turn: int,
    source_turn_number: int,
    source_turn: TurnInfo,
    segment_solves: tuple[AcceleratedSegmentResult, ...],
    resolved_mask: ResolvedHullCatalogMask | None = None,
) -> RowComplete:
    """Build terminal stream state for an accelerated backfill row."""
    segment_payloads = [
        segment.payload for segment in segment_solves if segment.payload is not None
    ]
    target = next(
        (segment for segment in segment_solves if segment.segment.host_turn == target_host_turn),
        None,
    )
    if target is None or target.catalog is None or target.problem is None:
        skip = admission_skip_for_status(STATUS_NO_PRIOR_TURN)
        return RowComplete(
            result=InferenceResult(status=skip.status, solutions=(), diagnostics={}),
            wire_payload=row_complete_wire_payload_from_api_payload(
                admission_skip_api_payload(skip)
            ),
        )

    result = InferenceResult(
        status=target.result.status,
        solutions=target.result.solutions,
        diagnostics={
            **target.result.diagnostics,
            "accelerated_segments": segment_payloads,
        },
    )
    target_payload = target.payload
    segment_payloads_for_targets = [target_payload] if target_payload is not None else []
    api_payload = payload_with_host_turn_targets(
        inference_result_to_api_payload(
            result,
            target.catalog,
            target.observation,
            source_turn,
            target.problem,
            policy_steps_attempted=target.policy_steps_attempted,
            step_diagnostics=target.step_diagnostics,
            extra_diagnostics={
                "accelerated_backfill": True,
                "accelerated_backfill_source_turn": source_turn_number,
                "accelerated_backfill_host_turn": target_host_turn,
                "accelerated_backfill_segment_id": target.segment.segment_id,
                "accelerated_segments": segment_payloads,
            },
            resolved_mask=resolved_mask,
        ),
        segment_payloads_for_targets,
    )
    return RowComplete(
        result=result,
        wire_payload=row_complete_wire_payload_from_api_payload(api_payload),
    )
