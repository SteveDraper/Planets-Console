"""SAT admission for pinned vs uncharacterized departure.

Refuse military SAT when a departure pin fails on a class that can move
military, when an unknown-class outgoing pairing leave is unpinned, or when
the ``RowLattice`` has a departure or an arrival of unknown class. Every hidden
departure is one, so a visible class drop that covers the idle-dock budget is
judged by its own class and pin. Pin absence on a class that did not drop is
not a fail. True-freighter unpin still admits SAT. Case-2 emit (placeholders,
leftover, lattice signatures) is ``uncharacterized_roster``. Persist, stream,
and export carry that status.
Contract: design-military-score-build-inference.md §3.12.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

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
    PairingMatch,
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

MILITARY_SAT_REFUSED_REASON = "unpinned_military_departure"


@dataclass(frozen=True)
class MilitarySatAdmission:
    """Whether ``tier_solve`` may build a military catalog and run CP-SAT."""

    admitted: bool
    pins: tuple[DeparturePin, ...]
    refused_class: FleetShipClass | None = None


def class_can_move_military(ship_class: FleetShipClass) -> bool:
    """True for warships; false for true-freighter."""
    return ship_class != "freighter"


def _is_unknown_class_outgoing_leave(match: PairingMatch) -> bool:
    """True for a PP-gap gift whose hull class is not pinned on either column."""
    return match.family == "gift" and match.is_unpinned_class_choice()


def military_sat_admission(
    lattice: RowLattice,
    pins: tuple[DeparturePin, ...],
    pairing: PublicScoreboardPairing,
) -> MilitarySatAdmission:
    """Admit SAT unless a military-moving class is unpinned.

    Pin fail on a class that can move military refuses with that class. A
    departure, arrival or outgoing pairing leave of unknown class could be a
    warship, so it refuses with no class. Pin absence on a class that did not
    drop is not a fail. Unique-fill and prior-fleet decrease candidates are not
    this gate.
    """
    for pin in pins:
        if pin.kind == "fail" and class_can_move_military(pin.ship_class):
            return MilitarySatAdmission(admitted=False, pins=pins, refused_class=pin.ship_class)
    has_unknown_class_movement = (
        lattice.has_unknown_class_departure
        or lattice.has_unknown_class_arrival
        or any(_is_unknown_class_outgoing_leave(match) for match in pairing.matches)
    )
    return MilitarySatAdmission(admitted=not has_unknown_class_movement, pins=pins)


def resolve_military_sat_admission(
    observation: InferenceObservation,
    *,
    pairing: PublicScoreboardPairing,
    idle_dock: TransferBudget,
    prior_ledger: FleetAcquisitionLedger,
    this_turn_ships: Sequence[Ship],
    hulls_by_id: dict[int, Hull],
) -> MilitarySatAdmission:
    lattice = row_lattice(
        public_scoreboard_row_from_observation(observation),
        idle_dock,
        has_trade=pairing.has_trade,
    )
    pins = departure_pin(
        observation,
        prior_ledger,
        this_turn_ships,
        hulls_by_id=hulls_by_id,
    )
    return military_sat_admission(lattice, pins, pairing)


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
    prior_fleet_records: tuple[FleetShipRecord, ...] = (),
) -> tuple[MilitarySatAdmission, PublicScoreboardPairing, TransferBudget]:
    """Admit or refuse SAT from one pairing/idle-dock classification and pin."""
    pairing, idle_dock = pairing_and_idle_dock_from_turn(observation, turn)
    admission = resolve_military_sat_admission(
        observation,
        pairing=pairing,
        idle_dock=idle_dock,
        prior_ledger=FleetAcquisitionLedger(
            player_id=observation.player_id,
            records=list(prior_fleet_records),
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
) -> InferenceResult:
    """Case-2 emit from an already-classified pairing."""
    return uncharacterized_roster_result_from_pairing(
        observation,
        pairing,
        idle_dock,
        turn,
        prior_fleet_records,
        diagnostics={
            "reason": MILITARY_SAT_REFUSED_REASON,
            "satAdmitted": False,
        },
    )


def military_sat_refusal_from_turn(
    observation: InferenceObservation,
    turn: TurnInfo,
    prior_fleet_records: tuple[FleetShipRecord, ...] = (),
) -> InferenceResult | None:
    """Case-2 emit when SAT is refused, or None when SAT may run."""
    admission, pairing, idle_dock = military_sat_admission_from_turn(
        observation,
        turn,
        prior_fleet_records,
    )
    if admission.admitted:
        return None
    return military_sat_refusal_from_pairing(
        observation,
        pairing,
        idle_dock,
        turn,
        prior_fleet_records,
    )
