"""The prior fleet scores inference solves with, as one value.

Imports no export context or compute code, so the solver can depend on it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from api.analytics.fleet.max_tech import max_tech_by_axis_from_fleet_records
from api.analytics.fleet.types import FleetShipRecord
from api.analytics.military_score_inference.fleet_torp_overlay import (
    FleetTorpOverlay,
    overlay_from_fleet_records,
)
from api.analytics.military_score_inference.tier_policy import resolve_fleet_inference_tuning
from api.models.game import TurnInfo

FleetTorpInputStatus = Literal["not_applicable", "pending", "applied", "unavailable"]


@dataclass(frozen=True)
class PriorTurnFleetTorpResolution:
    """The prior fleet one solve reads: torp overlay, max tech, ship records and input status.

    ``applied`` means the overlay and max tech come from fleet evidence: a
    prior-turn ledger, or the ships an accelerated window's solutions built
    (``prior_fleet_for_segment``). ``max_tech_by_axis`` then holds per-axis max
    catalog techlevels on that fleet (keys ``hulls``/``engines``/``beams``/
    ``launchers``; axes with no evidence omitted). Otherwise the mapping is empty
    and early tech gates keep their YAML constants.

    ``records`` are the ledger ships that departures, SAT admission and roster
    pairing read. They need not be what the overlay was built from. None means no
    prior ledger was loaded, so the fleet is unknown; an empty tuple is a loaded
    fleet with no ships. ``input_status`` does not tell the two apart, because
    window evidence is ``applied`` without a ledger.
    """

    overlay: FleetTorpOverlay | None
    input_status: FleetTorpInputStatus
    max_tech_by_axis: dict[str, int] = field(default_factory=dict)
    records: tuple[FleetShipRecord, ...] | None = None

    @property
    def known_records(self) -> tuple[FleetShipRecord, ...]:
        """The ships on record, for a reader to which an unknown fleet adds none."""
        return self.records or ()

    def prior_fleet_max_tech_for_admission(self) -> dict[str, int] | None:
        """Prior-fleet max tech for early inference gates, or ``None`` when not applied.

        Callers that admit prior-fleet tech into inference must use this helper
        rather than re-encoding the ``input_status == "applied"`` gate.
        """
        if self.input_status != "applied":
            return None
        return dict(self.max_tech_by_axis)


UNAVAILABLE_PRIOR_FLEET = PriorTurnFleetTorpResolution(overlay=None, input_status="unavailable")


def resolution_from_fleet_records(
    records: list[FleetShipRecord],
    *,
    catalog_turn: TurnInfo,
    input_status: FleetTorpInputStatus = "applied",
    option_set_mass_threshold: float | None = None,
) -> PriorTurnFleetTorpResolution:
    """Build the resolution from a loaded fleet, reading tech levels from ``catalog_turn``."""
    threshold = (
        resolve_fleet_inference_tuning().option_set_mass_threshold
        if option_set_mass_threshold is None
        else option_set_mass_threshold
    )
    return PriorTurnFleetTorpResolution(
        overlay=overlay_from_fleet_records(
            records,
            option_set_mass_threshold=threshold,
        ),
        input_status=input_status,
        max_tech_by_axis=max_tech_by_axis_from_fleet_records(
            records,
            catalog_turn,
            option_set_mass_threshold=threshold,
        ),
        records=tuple(records),
    )
