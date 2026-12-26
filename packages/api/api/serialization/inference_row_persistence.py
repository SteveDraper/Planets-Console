"""Codecs for persisted military score build inference row terminal state."""

from __future__ import annotations

from dataclasses import dataclass, replace

from dacite import from_dict

from api.analytics.military_score_inference.host_turn_targets import (
    HostTurnFunctionalTarget,
    host_turn_functional_target_from_persistence_dict,
    host_turn_functional_target_to_persistence_dict,
    host_turn_functional_target_to_wire_dict,
    host_turn_targets_from_accelerated_segments,
    host_turn_targets_from_wire_event,
)
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    FleetTorpInputStatus,
)
from api.analytics.military_score_inference.tier_emission_ledger import (
    compact_tier_emissions_from_step_diagnostics,
    tier_emissions_from_wire_complete,
)
from api.serialization.codecs import DACITE_CONFIG, dataclass_to_json, object_entries
from api.serialization.uncharacterized_roster import (
    departure_pins_from_json,
    departure_pins_to_json,
    departure_receivers_from_json,
    departure_receivers_to_json,
    donor_ledgers_from_json,
    donor_ledgers_to_json,
    leftover_from_json,
    leftover_to_json,
)
from api.transport.inference_stream import inference_complete_functional_fields

INFERENCE_ROW_PERSISTENCE_VERSION = 2


@dataclass
class PersistedInferenceRow:
    """Terminal wire ``complete`` payload fields (without ``playerId``).

    Durable storage keeps functional row state: status, summary, solutions,
    ``placeholders``, leftover (point ``unexplainedMilitaryDelta2x`` or tagged
    unknown-loss leftover), ``latticeSignatures``, exact-set ``departurePins``,
    ``departureReceivers``, ``donorLedgers``, ``host_turn_targets``, and a compact
    ``tier_emissions`` ledger. Solver ``diagnostics`` (including full action catalogs)
    are wire/live-only and must not be written to storage.
    """

    status: str
    summary: str
    solution_count: int
    is_complete: bool
    solutions: list[dict[str, object]]
    diagnostics: dict[str, object] | None = None
    host_turn_targets: list[HostTurnFunctionalTarget] | None = None
    fleet_torp_input_status: FleetTorpInputStatus | None = None
    tier_emissions: list[dict[str, object]] | None = None
    placeholders: list[dict[str, object]] | None = None
    unexplained_military_delta_2x: int | None = None
    leftover: dict[str, object] | None = None
    lattice_signatures: list[dict[str, object]] | None = None
    departure_pins: list[dict[str, object]] | None = None
    departure_receivers: list[dict[str, object]] | None = None
    donor_ledgers: list[dict[str, object]] | None = None
    persistence_version: int | None = None
    evidence_generation: int | None = None


def persisted_inference_row_from_json(data: dict) -> PersistedInferenceRow:
    payload = dict(data)
    raw_targets = payload.pop("host_turn_targets", None)
    fleet_torp_input_status = payload.pop(
        "fleetTorpInputStatus",
        payload.pop("fleet_torp_input_status", None),
    )
    raw_tier_emissions = payload.pop(
        "tierEmissions",
        payload.pop("tier_emissions", None),
    )
    raw_placeholders = payload.pop("placeholders", None)
    point_leftover = payload.pop(
        "unexplainedMilitaryDelta2x",
        payload.pop("unexplained_military_delta_2x", None),
    )
    tagged_leftover = payload.pop("leftover", None)
    raw_signatures = payload.pop(
        "latticeSignatures",
        payload.pop("lattice_signatures", None),
    )
    raw_departure_pins = payload.pop(
        "departurePins",
        payload.pop("departure_pins", None),
    )
    raw_departure_receivers = payload.pop("departureReceivers", None)
    raw_donor_ledgers = payload.pop("donorLedgers", None)
    raw_evidence_generation = payload.pop(
        "evidenceGeneration",
        payload.pop("evidence_generation", None),
    )
    row = from_dict(
        data_class=PersistedInferenceRow,
        data=payload,
        config=DACITE_CONFIG,
    )
    if isinstance(fleet_torp_input_status, str):
        row = replace(row, fleet_torp_input_status=fleet_torp_input_status)  # type: ignore[arg-type]
    # JSON true is a Python int, and it is not a generation: such a row is unstamped.
    if isinstance(raw_evidence_generation, int) and not isinstance(raw_evidence_generation, bool):
        row = replace(row, evidence_generation=raw_evidence_generation)
    if isinstance(raw_tier_emissions, list):
        compact = compact_tier_emissions_from_step_diagnostics(raw_tier_emissions)
        row = replace(row, tier_emissions=compact or None)
    if isinstance(raw_placeholders, list):
        placeholders = [entry for entry in raw_placeholders if isinstance(entry, dict)]
        row = replace(row, placeholders=placeholders)
    leftover_wire, unexplained = _durable_leftover_fields(
        tagged_leftover=tagged_leftover,
        unexplained_military_delta_2x=(
            point_leftover
            if isinstance(point_leftover, int) and not isinstance(point_leftover, bool)
            else None
        ),
    )
    if leftover_wire is not None or unexplained is not None:
        row = replace(
            row,
            leftover=leftover_wire,
            unexplained_military_delta_2x=unexplained,
        )
    if isinstance(raw_signatures, list):
        signatures = [entry for entry in raw_signatures if isinstance(entry, dict)]
        row = replace(row, lattice_signatures=signatures)
    departure_pins = _durable_departure_pins(raw_departure_pins)
    if departure_pins is not None:
        row = replace(row, departure_pins=departure_pins)
    departure_receivers = _durable_departure_receivers(raw_departure_receivers)
    if departure_receivers is not None:
        row = replace(row, departure_receivers=departure_receivers)
    donor_ledgers = _durable_donor_ledgers(raw_donor_ledgers)
    if donor_ledgers is not None:
        row = replace(row, donor_ledgers=donor_ledgers)
    if not isinstance(raw_targets, list):
        return row
    targets = [
        host_turn_functional_target_from_persistence_dict(entry)
        for entry in raw_targets
        if isinstance(entry, dict)
    ]
    if not targets:
        return row
    return replace(row, host_turn_targets=targets)


def persisted_inference_row_to_json(row: PersistedInferenceRow) -> dict:
    payload = dataclass_to_json(row)
    # Never persist wire/live solver diagnostics (action catalogs can be tens of MB).
    payload.pop("diagnostics", None)
    # Prefer camelCase wire keys for first-class ledger fields.
    payload.pop("fleet_torp_input_status", None)
    payload.pop("tier_emissions", None)
    payload.pop("unexplained_military_delta_2x", None)
    payload.pop("lattice_signatures", None)
    payload.pop("departure_pins", None)
    payload.pop("departure_receivers", None)
    payload.pop("donor_ledgers", None)
    payload.pop("evidence_generation", None)
    if row.evidence_generation is not None:
        payload["evidenceGeneration"] = row.evidence_generation
    if row.fleet_torp_input_status is not None:
        payload["fleetTorpInputStatus"] = row.fleet_torp_input_status
    if row.tier_emissions is not None:
        payload["tierEmissions"] = row.tier_emissions
    if row.placeholders is not None:
        payload["placeholders"] = row.placeholders
    leftover_wire, unexplained = _durable_leftover_fields(
        tagged_leftover=row.leftover,
        unexplained_military_delta_2x=row.unexplained_military_delta_2x,
    )
    payload.pop("leftover", None)
    payload.pop("unexplainedMilitaryDelta2x", None)
    if leftover_wire is not None:
        payload["leftover"] = leftover_wire
    if unexplained is not None:
        payload["unexplainedMilitaryDelta2x"] = unexplained
    if row.lattice_signatures is not None:
        payload["latticeSignatures"] = row.lattice_signatures
    payload.pop("departurePins", None)
    departure_pins = _durable_departure_pins(row.departure_pins)
    if departure_pins is not None:
        payload["departurePins"] = departure_pins
    if row.departure_receivers is not None:
        payload["departureReceivers"] = row.departure_receivers
    if row.donor_ledgers is not None:
        payload["donorLedgers"] = row.donor_ledgers
    if row.host_turn_targets is not None:
        payload["host_turn_targets"] = [
            host_turn_functional_target_to_persistence_dict(target)
            for target in row.host_turn_targets
        ]
    return payload


def upgrade_persisted_inference_row(
    row: PersistedInferenceRow,
) -> tuple[PersistedInferenceRow, bool]:
    """Normalize a row for durable storage / read: targets yes, diagnostics no.

    Extracts ``host_turn_targets`` from legacy ``diagnostics.accelerated_segments``
    when targets are missing, then clears diagnostics so action catalogs are never
    written or left on the in-memory row after upgrade. Compact ``tier_emissions``
    are preserved when already present; fat step diagnostics are not reconstructed.
    """
    host_turn_targets = row.host_turn_targets
    tier_emissions = row.tier_emissions
    if not host_turn_targets and row.diagnostics is not None:
        upgraded_targets = host_turn_targets_from_accelerated_segments(
            row.diagnostics.get("accelerated_segments"),
        )
        if upgraded_targets:
            host_turn_targets = list(upgraded_targets)
    if not tier_emissions and row.diagnostics is not None:
        attempts = row.diagnostics.get("policy_step_attempts")
        if isinstance(attempts, list):
            compact = compact_tier_emissions_from_step_diagnostics(attempts)
            if compact:
                tier_emissions = compact

    upgraded = replace(
        row,
        host_turn_targets=host_turn_targets,
        tier_emissions=tier_emissions,
        diagnostics=None,
        persistence_version=INFERENCE_ROW_PERSISTENCE_VERSION,
    )
    return upgraded, upgraded != row


def persisted_inference_row_from_wire_complete(
    wire_event: dict[str, object],
) -> PersistedInferenceRow:
    """Build a durable row from a wire ``complete`` event.

    Solutions, host-turn targets, fleet torp input status, and compact tier
    emissions are kept; solver diagnostics are omitted.
    """
    wire_solutions = wire_event.get("solutions")
    host_turn_targets = list(host_turn_targets_from_wire_event(wire_event))
    placeholders, unexplained = inference_complete_functional_fields(wire_event)
    leftover_wire, unexplained = _durable_leftover_fields(
        tagged_leftover=wire_event.get("leftover"),
        unexplained_military_delta_2x=unexplained,
    )
    raw_signatures = wire_event.get("latticeSignatures")
    raw_departure_pins = wire_event.get("departurePins")
    fleet_torp_input_status = wire_event.get("fleetTorpInputStatus")
    return PersistedInferenceRow(
        status=str(wire_event.get("status", "")),
        summary=str(wire_event.get("summary", "")),
        solution_count=int(wire_event.get("solutionCount", 0)),
        is_complete=bool(wire_event.get("isComplete", True)),
        solutions=wire_solutions if isinstance(wire_solutions, list) else [],
        diagnostics=None,
        host_turn_targets=host_turn_targets or None,
        fleet_torp_input_status=(
            fleet_torp_input_status  # type: ignore[arg-type]
            if isinstance(fleet_torp_input_status, str)
            else None
        ),
        tier_emissions=tier_emissions_from_wire_complete(wire_event),
        placeholders=placeholders,
        unexplained_military_delta_2x=unexplained,
        leftover=leftover_wire,
        lattice_signatures=object_entries(raw_signatures),
        departure_pins=_durable_departure_pins(raw_departure_pins),
        departure_receivers=_durable_departure_receivers(wire_event.get("departureReceivers")),
        donor_ledgers=_durable_donor_ledgers(wire_event.get("donorLedgers")),
        persistence_version=INFERENCE_ROW_PERSISTENCE_VERSION,
    )


def wire_complete_from_persisted_row(row: PersistedInferenceRow) -> dict[str, object]:
    payload: dict[str, object] = {
        "type": "complete",
        "status": row.status,
        "summary": row.summary,
        "solutionCount": row.solution_count,
        "isComplete": row.is_complete,
        "solutions": row.solutions,
    }
    if row.diagnostics is not None:
        payload["diagnostics"] = row.diagnostics
    if row.host_turn_targets is not None:
        payload["hostTurnTargets"] = [
            host_turn_functional_target_to_wire_dict(target) for target in row.host_turn_targets
        ]
    if row.fleet_torp_input_status is not None:
        payload["fleetTorpInputStatus"] = row.fleet_torp_input_status
    if row.tier_emissions is not None:
        payload["tierEmissions"] = row.tier_emissions
    if row.placeholders is not None:
        payload["placeholders"] = row.placeholders
    leftover_wire, unexplained = _durable_leftover_fields(
        tagged_leftover=row.leftover,
        unexplained_military_delta_2x=row.unexplained_military_delta_2x,
    )
    if leftover_wire is not None:
        payload["leftover"] = leftover_wire
    if unexplained is not None:
        payload["unexplainedMilitaryDelta2x"] = unexplained
    if row.lattice_signatures is not None:
        payload["latticeSignatures"] = row.lattice_signatures
    departure_pins = _durable_departure_pins(row.departure_pins)
    if departure_pins is not None:
        payload["departurePins"] = departure_pins
    if row.departure_receivers is not None:
        payload["departureReceivers"] = row.departure_receivers
    if row.donor_ledgers is not None:
        payload["donorLedgers"] = row.donor_ledgers
    if row.evidence_generation is not None:
        payload["evidenceGeneration"] = row.evidence_generation
    return payload


def _durable_leftover_fields(
    *,
    tagged_leftover: object,
    unexplained_military_delta_2x: int | None,
) -> tuple[dict[str, object] | None, int | None]:
    """Persist tagged leftover; never write a bound as a point leftover field."""
    if isinstance(tagged_leftover, dict):
        leftover = leftover_from_json(tagged_leftover)
        leftover_wire = leftover_to_json(leftover)
        if leftover.kind == "unknown_loss_bound":
            return leftover_wire, None
        return leftover_wire, leftover.unexplained_military_delta_2x
    return None, unexplained_military_delta_2x


def _durable_departure_pins(raw_departure_pins: object) -> list[dict[str, object]] | None:
    """Canonical exact-set pin wire; omit when empty or absent."""
    if not isinstance(raw_departure_pins, list) or not raw_departure_pins:
        return None
    return departure_pins_to_json(departure_pins_from_json(raw_departure_pins))


def _durable_departure_receivers(
    raw_departure_receivers: object,
) -> list[dict[str, object]] | None:
    """Canonical receivers wire: an empty list stays empty, None means not recorded."""
    if raw_departure_receivers is None:
        return None
    return departure_receivers_to_json(departure_receivers_from_json(raw_departure_receivers))


def _durable_donor_ledgers(raw_donor_ledgers: object) -> list[dict[str, object]] | None:
    """Canonical donor ledgers wire: an empty list stays empty, None means not evaluated."""
    if raw_donor_ledgers is None:
        return None
    return donor_ledgers_to_json(donor_ledgers_from_json(raw_donor_ledgers))
