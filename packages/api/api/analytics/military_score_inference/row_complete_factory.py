"""Factory for terminal RowComplete domain events."""

from __future__ import annotations

from dataclasses import replace

from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.host_turn_targets import (
    host_turn_functional_targets_from_wire_list,
)
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.inference_api_payload import (
    format_inference_summary,
    inference_api_payload,
    inference_result_to_api_payload,
)
from api.analytics.military_score_inference.inference_stream_domain_events import (
    RowComplete,
    RowCompleteWirePayload,
)
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceProblem,
    InferenceResult,
)
from api.analytics.military_score_inference.policy_ladder import finalize_policy_ladder_result
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
    fleet_torp_input_status_diagnostics,
)
from api.analytics.military_score_inference.solver import STATUS_STOPPED
from api.models.game import TurnInfo
from api.serialization.codecs import object_entries
from api.transport.inference_stream import inference_complete_functional_fields


def row_complete_wire_payload_from_api_payload(
    payload: dict[str, object],
) -> RowCompleteWirePayload:
    diagnostics = payload.get("diagnostics")
    wire_solutions = payload.get("solutions")
    host_turn_targets = host_turn_functional_targets_from_wire_list(payload.get("hostTurnTargets"))
    placeholders, unexplained = inference_complete_functional_fields(payload)
    leftover = payload.get("leftover")
    return RowCompleteWirePayload(
        status=str(payload.get("status", "")),
        summary=str(payload.get("summary", "")),
        solution_count=int(payload.get("solutionCount", 0)),
        is_complete=bool(payload.get("isComplete", True)),
        solutions=wire_solutions if isinstance(wire_solutions, list) else [],
        diagnostics=diagnostics if isinstance(diagnostics, dict) else None,
        host_turn_targets=host_turn_targets,
        placeholders=placeholders,
        unexplained_military_delta_2x=unexplained,
        leftover=leftover if isinstance(leftover, dict) else None,
        lattice_signatures=object_entries(payload.get("latticeSignatures")),
        departure_pins=object_entries(payload.get("departurePins")),
        departure_receivers=object_entries(payload.get("departureReceivers")),
        donor_ledgers=object_entries(payload.get("donorLedgers")),
    )


def row_complete_with_summary(
    result: InferenceResult,
    *,
    summary: str | None = None,
) -> RowComplete:
    """A terminal for a result with no solve context; its diagnostics are the result's own."""
    return RowComplete(
        result=result,
        wire_payload=row_complete_wire_payload_from_api_payload(
            inference_api_payload(
                result,
                summary=summary or format_inference_summary(result),
                diagnostics=result.diagnostics,
            )
        ),
    )


def row_complete_from_ladder_finalize(
    result: InferenceResult,
    catalog: ActionCatalog | None,
    problem: InferenceProblem | None,
    policy_steps_attempted: list[str],
    step_diagnostics: list[dict[str, object]],
    *,
    observation: InferenceObservation,
    turn: TurnInfo,
    prior_fleet: PriorTurnFleetTorpResolution | None,
    resolved_mask: ResolvedHullCatalogMask | None = None,
) -> RowComplete:
    """The terminal for a finished ladder, with the payload a batch solve gives the row.

    ``prior_fleet`` is the row's own; the terminal reports its input status.
    """
    return RowComplete(
        result=result,
        wire_payload=row_complete_wire_payload_from_api_payload(
            inference_result_to_api_payload(
                result,
                catalog,
                observation,
                turn,
                problem,
                policy_steps_attempted=policy_steps_attempted,
                step_diagnostics=step_diagnostics,
                extra_diagnostics=fleet_torp_input_status_diagnostics(prior_fleet),
                resolved_mask=resolved_mask,
            )
        ),
    )


def _stopped_wire_payload_from_base(
    base: RowComplete,
    stopped_result: InferenceResult,
) -> RowCompleteWirePayload:
    return RowCompleteWirePayload(
        status=stopped_result.status,
        summary=format_inference_summary(stopped_result),
        solution_count=len(stopped_result.solutions),
        is_complete=True,
        solutions=base.wire_payload.solutions,
        diagnostics={
            **(base.wire_payload.diagnostics or {}),
            "stopped_reason": "cancelled",
        },
        placeholders=base.wire_payload.placeholders,
        unexplained_military_delta_2x=base.wire_payload.unexplained_military_delta_2x,
        leftover=base.wire_payload.leftover,
        lattice_signatures=base.wire_payload.lattice_signatures,
        departure_pins=base.wire_payload.departure_pins,
        departure_receivers=base.wire_payload.departure_receivers,
        donor_ledgers=base.wire_payload.donor_ledgers,
    )


def stopped_row_complete_from_base(base: RowComplete) -> RowComplete:
    """The terminal for a halted row that shows what ``base`` does."""
    stopped_result = replace(
        base.result,
        status=STATUS_STOPPED,
        diagnostics={**base.result.diagnostics, "stopped_reason": "cancelled"},
    )
    return RowComplete(
        result=stopped_result,
        wire_payload=_stopped_wire_payload_from_base(base, stopped_result),
    )


def stopped_row_complete_from_ladder(
    ladder_state: PolicyLadderState,
    observation: InferenceObservation,
    turn: TurnInfo,
    *,
    prior_fleet: PriorTurnFleetTorpResolution | None,
) -> RowComplete:
    """The terminal for a row halted on ``ladder_state``, with any solutions it holds.

    A ladder with none reports just the stop reason, its departure receivers, its
    donor ledgers and the input status of ``prior_fleet``, the row's own.
    """
    if ladder_state.merged_solutions:
        result, catalog, problem, policy_steps_attempted, step_diagnostics = (
            finalize_policy_ladder_result(ladder_state, observation, turn)
        )
        return stopped_row_complete_from_base(
            row_complete_from_ladder_finalize(
                result,
                catalog,
                problem,
                policy_steps_attempted,
                step_diagnostics,
                observation=observation,
                turn=turn,
                prior_fleet=prior_fleet,
                resolved_mask=ladder_state.resolved_mask,
            )
        )
    return row_complete_with_summary(
        InferenceResult(
            status=STATUS_STOPPED,
            solutions=(),
            diagnostics={
                "stopped_reason": "cancelled",
                **fleet_torp_input_status_diagnostics(prior_fleet),
            },
            departure_receivers=ladder_state.departure_receivers,
            donor_ledgers=ladder_state.donor_ledgers,
        )
    )
