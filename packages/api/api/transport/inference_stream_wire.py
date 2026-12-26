"""Map inference stream domain events to NDJSON wire dicts."""

from __future__ import annotations

from api.analytics.military_score_inference.host_turn_targets import (
    host_turn_functional_target_to_wire_dict,
    host_turn_functional_targets_from_wire_list,
)
from api.analytics.military_score_inference.inference_api_payload import (
    serialize_solutions_with_arithmetic,
)
from api.analytics.military_score_inference.inference_stream_domain_events import (
    GlobalPauseChanged,
    HeldSolutionsUpdated,
    InferenceStreamDomainEvent,
    RowComplete,
    RowFailed,
    TierProgress,
    WorkAccepted,
)
from api.analytics.military_score_inference.models import InferenceObservation
from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
    fleet_torp_complete_wire_fields,
)
from api.analytics.military_score_inference.ship_first_family import (
    is_ship_first_overshoot_list,
)
from api.analytics.military_score_inference.tier_emission_ledger import (
    compact_tier_emissions_from_step_diagnostics,
    tier_emissions_from_wire_complete,
)
from api.models.game import TurnInfo
from api.serialization.codecs import object_entries
from api.transport.inference_stream import (
    inference_complete_event,
    inference_complete_functional_fields,
    inference_error_event,
    inference_global_pause_event,
    inference_progress_event,
    inference_solution_event,
    inference_work_accepted_event,
)


def _wire_host_turn_targets(
    host_turn_targets: object,
) -> list[dict[str, object]] | None:
    parsed = host_turn_functional_targets_from_wire_list(host_turn_targets)
    if parsed is None:
        return None
    return [host_turn_functional_target_to_wire_dict(target) for target in parsed]


def _tier_emissions_for_complete_wire(
    *,
    payload: dict[str, object] | None = None,
    diagnostics: dict[str, object] | None = None,
) -> list[dict[str, object]] | None:
    if payload is not None:
        from_payload = tier_emissions_from_wire_complete(payload)
        if from_payload is not None:
            return from_payload
    if diagnostics is None:
        return None
    attempts = diagnostics.get("policy_step_attempts")
    if not isinstance(attempts, list) or not attempts:
        return None
    emissions = compact_tier_emissions_from_step_diagnostics(attempts)
    return emissions or None


def inference_api_payload_to_wire_complete(
    payload: dict[str, object],
) -> dict[str, object]:
    """Shape a scores row inference API payload into a terminal wire ``complete`` event."""
    wire_solutions = payload.get("solutions")
    diagnostics = payload.get("diagnostics")
    diagnostics_dict = diagnostics if isinstance(diagnostics, dict) else None
    fleet_torp_input_status, fleet_torp_overlay_belief_set_torp_ids = (
        fleet_torp_complete_wire_fields(
            diagnostics=diagnostics_dict,
            fleet_torp_input_status=payload.get("fleetTorpInputStatus"),
            fleet_torp_overlay_belief_set_torp_ids=payload.get("fleetTorpOverlayBeliefSetTorpIds"),
        )
    )
    placeholders, unexplained_military_delta_2x = inference_complete_functional_fields(payload)
    return inference_complete_event(
        status=str(payload.get("status", "")),
        summary=str(payload.get("summary", "")),
        solution_count=int(payload.get("solutionCount", 0)),
        is_complete=bool(payload.get("isComplete", True)),
        diagnostics=diagnostics_dict,
        solutions=wire_solutions if isinstance(wire_solutions, list) else [],
        host_turn_targets=_wire_host_turn_targets(payload.get("hostTurnTargets")),
        fleet_torp_input_status=fleet_torp_input_status,
        fleet_torp_overlay_belief_set_torp_ids=fleet_torp_overlay_belief_set_torp_ids,
        tier_emissions=_tier_emissions_for_complete_wire(
            payload=payload,
            diagnostics=diagnostics_dict,
        ),
        placeholders=placeholders,
        unexplained_military_delta_2x=unexplained_military_delta_2x,
        leftover=payload.get("leftover") if isinstance(payload.get("leftover"), dict) else None,
        lattice_signatures=object_entries(payload.get("latticeSignatures")),
        departure_pins=object_entries(payload.get("departurePins")),
        departure_receivers=object_entries(payload.get("departureReceivers")),
        donor_ledgers=object_entries(payload.get("donorLedgers")),
    )


def row_complete_to_complete_wire_event(
    event: RowComplete,
) -> dict[str, object]:
    """Shape a ``RowComplete`` into a terminal wire ``complete`` event."""
    payload = event.wire_payload
    wire_targets = None
    if payload.host_turn_targets is not None:
        wire_targets = [
            host_turn_functional_target_to_wire_dict(target) for target in payload.host_turn_targets
        ]
    fleet_torp_input_status, fleet_torp_overlay_belief_set_torp_ids = (
        fleet_torp_complete_wire_fields(diagnostics=payload.diagnostics)
    )
    return inference_complete_event(
        status=payload.status,
        summary=payload.summary,
        solution_count=payload.solution_count,
        is_complete=payload.is_complete,
        diagnostics=payload.diagnostics,
        solutions=payload.solutions,
        host_turn_targets=wire_targets,
        fleet_torp_input_status=fleet_torp_input_status,
        fleet_torp_overlay_belief_set_torp_ids=fleet_torp_overlay_belief_set_torp_ids,
        tier_emissions=_tier_emissions_for_complete_wire(diagnostics=payload.diagnostics),
        placeholders=payload.placeholders,
        unexplained_military_delta_2x=payload.unexplained_military_delta_2x,
        leftover=payload.leftover,
        lattice_signatures=payload.lattice_signatures,
        departure_pins=payload.departure_pins,
        departure_receivers=payload.departure_receivers,
        donor_ledgers=payload.donor_ledgers,
    )


def domain_event_to_wire_events(
    event: InferenceStreamDomainEvent,
    *,
    observation: InferenceObservation,
    turn: TurnInfo,
    fleet_torp_input_status: str | None = None,
) -> list[dict[str, object]]:
    """Convert one scheduler domain event into zero or more NDJSON wire dicts."""
    if isinstance(event, HeldSolutionsUpdated):
        if is_ship_first_overshoot_list(event.solutions):
            return []
        wire_observation = event.observation or observation
        serialized = serialize_solutions_with_arithmetic(
            wire_observation,
            event.catalog,
            event.solutions,
        )
        segment_id = event.segment_id
        return [
            inference_solution_event(
                serialized,
                segment_id=segment_id,
                scoreboard_delta_source=(
                    wire_observation.scoreboard_delta_source if segment_id is not None else None
                ),
                fleet_torp_input_status=fleet_torp_input_status,
            )
        ]

    if isinstance(event, TierProgress):
        return [
            inference_progress_event(
                policy_step_id=event.policy_step_id,
                combo_count=event.combo_count,
                held_count=event.held_count,
            )
        ]

    if isinstance(event, RowComplete):
        return [row_complete_to_complete_wire_event(event)]

    if isinstance(event, RowFailed):
        return [inference_error_event(event.detail)]

    if isinstance(event, GlobalPauseChanged):
        return [inference_global_pause_event(paused=event.paused)]

    if isinstance(event, WorkAccepted):
        return [inference_work_accepted_event()]

    raise TypeError(f"Unsupported inference stream domain event: {type(event)!r}")
