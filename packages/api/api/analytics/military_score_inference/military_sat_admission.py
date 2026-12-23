"""SAT admission for pinned vs uncharacterized departure.

Refuse military SAT when either class has fewer unalibied prior ships than must
have departed, when a departure pin fails on a class that can move military, or
when the ``RowLattice`` has a departure or an arrival of unknown class. A
same-class swap needs a departure only when a prior fleet was loaded. Every
hidden departure is one of unknown class, so a visible class drop that covers the
idle-dock budget is judged by its own class and pin. Pin absence on a class that did not drop is
not a fail. A true-freighter drop with enough prior ships but no known spec still
admits SAT. Case-2 emit (placeholders, leftover, lattice signatures) is
``uncharacterized_roster``. Persist, stream, and export carry that status.
Contract: design-military-score-build-inference.md §3.12.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetShipClass,
    FleetShipRecord,
)
from api.analytics.military_score_inference.count_lattice import (
    DeparturePin,
    departure_pin,
)
from api.analytics.military_score_inference.models import InferenceObservation, InferenceResult
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PublicScoreboardPairing,
    RowLattice,
    TransferBudget,
    classify_public_scoreboard_pairing,
    public_scoreboard_row_from_observation,
    row_lattice,
    transfer_budget_for_row,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    public_scoreboard_rows_from_scores,
)
from api.analytics.military_score_inference.uncharacterized_roster import (
    uncharacterized_roster_result_from_pairing,
)
from api.models.components import Hull
from api.models.game import TurnInfo
from api.models.ship import Ship

MilitarySatRefusalReason = Literal["departure_count_short", "unpinned_military_departure"]


@dataclass(frozen=True)
class MilitarySatAdmission:
    """Whether ``tier_solve`` may build a military catalog and run CP-SAT."""

    pins: tuple[DeparturePin, ...]
    refusal_reason: MilitarySatRefusalReason | None = None
    refused_class: FleetShipClass | None = None

    @property
    def admitted(self) -> bool:
        return self.refusal_reason is None


def class_can_move_military(ship_class: FleetShipClass) -> bool:
    """True for warships; false for true-freighter."""
    return ship_class != "freighter"


def military_sat_admission(
    lattice: RowLattice,
    pins: tuple[DeparturePin, ...],
) -> MilitarySatAdmission:
    """Admit SAT unless a class is count-short or a military-moving class is unpinned.

    A count-short class refuses with that class, freighters included: too few of
    its prior ships can have left to meet its count. Pin fail refuses only on a class that
    can move military. A departure or arrival of unknown class could be a warship,
    so it refuses with no class. Pin absence on a class that did not drop is not a
    fail. Unique-fill and prior-fleet decrease candidates are not this gate.
    """
    for pin in pins:
        reason = _pin_refusal_reason(pin)
        if reason is not None:
            return MilitarySatAdmission(
                pins=pins, refusal_reason=reason, refused_class=pin.ship_class
            )
    if lattice.has_unknown_class_departure or lattice.has_unknown_class_arrival:
        return MilitarySatAdmission(pins=pins, refusal_reason="unpinned_military_departure")
    return MilitarySatAdmission(pins=pins)


def _pin_refusal_reason(pin: DeparturePin) -> MilitarySatRefusalReason | None:
    if pin.kind == "count_short":
        return "departure_count_short"
    if pin.kind == "fail" and class_can_move_military(pin.ship_class):
        return "unpinned_military_departure"
    return None


def resolve_military_sat_admission(
    observation: InferenceObservation,
    *,
    pairing: PublicScoreboardPairing,
    idle_dock: TransferBudget,
    prior_ledger: FleetAcquisitionLedger | None,
    this_turn_ships: Sequence[Ship],
    hulls_by_id: dict[int, Hull],
) -> MilitarySatAdmission:
    """Pin the row's departures and judge them; no ``prior_ledger`` is an unknown fleet."""
    lattice = row_lattice(
        public_scoreboard_row_from_observation(observation),
        idle_dock,
        trades=pairing.trades,
    )
    pins = departure_pin(lattice, prior_ledger, this_turn_ships, hulls_by_id=hulls_by_id)
    return military_sat_admission(lattice, pins)


def pairing_and_idle_dock_from_turn(
    observation: InferenceObservation,
    turn: TurnInfo,
) -> tuple[PublicScoreboardPairing, TransferBudget]:
    """Classify this row's pairing and idle-dock budget from the turn snapshot."""
    this_row = public_scoreboard_row_from_observation(observation)
    pairing = classify_public_scoreboard_pairing(
        this_row,
        public_scoreboard_rows_from_scores(
            turn.scores,
            this_player_id=observation.player_id,
            turn=turn,
        ),
        settings=turn.settings,
        is_after_ship_limit=observation.is_after_ship_limit,
    )
    idle_dock = transfer_budget_for_row(
        this_row,
        settings=turn.settings,
        is_after_ship_limit=observation.is_after_ship_limit,
    )
    return pairing, idle_dock


def military_sat_admission_from_turn(
    observation: InferenceObservation,
    turn: TurnInfo,
    prior_fleet_records: tuple[FleetShipRecord, ...] | None,
) -> tuple[MilitarySatAdmission, PublicScoreboardPairing, TransferBudget]:
    """Admit or refuse SAT from one pairing/idle-dock classification and pin.

    ``prior_fleet_records`` is None when no prior fleet was loaded.
    """
    pairing, idle_dock = pairing_and_idle_dock_from_turn(observation, turn)
    admission = resolve_military_sat_admission(
        observation,
        pairing=pairing,
        idle_dock=idle_dock,
        prior_ledger=(
            None
            if prior_fleet_records is None
            else FleetAcquisitionLedger(
                player_id=observation.player_id,
                records=list(prior_fleet_records),
            )
        ),
        this_turn_ships=turn.ships,
        hulls_by_id={hull.id: hull for hull in turn.hulls},
    )
    return admission, pairing, idle_dock


def military_sat_refusal_from_pairing(
    observation: InferenceObservation,
    pairing: PublicScoreboardPairing,
    idle_dock: TransferBudget,
    turn: TurnInfo,
    prior_fleet_records: tuple[FleetShipRecord, ...] = (),
    *,
    refusal_reason: MilitarySatRefusalReason,
) -> InferenceResult:
    """Case-2 emit from an already-classified pairing."""
    return uncharacterized_roster_result_from_pairing(
        observation,
        pairing,
        idle_dock,
        turn,
        prior_fleet_records,
        diagnostics={
            "reason": refusal_reason,
            "satAdmitted": False,
        },
    )
