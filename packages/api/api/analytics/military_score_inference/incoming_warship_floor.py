"""Incoming warship transfers scored by minimum legal hull fill.

For a row that one forced warship arrival explains, each acquired-warship donor
is a possible transfer if its prior-turn ledger is ensure-final and some active
known hull's minimum legal warship fill fits inside the observed military rise.
The remainder stays unexplained. Torpedo counts are not fitted onto those ships.
``incoming_warship_floor_step`` decides which rows qualify.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from api.analytics.fleet.field_constraints import known_positive_component_id
from api.analytics.fleet.types import CounterpartyFleetLoader, FleetShipRecord
from api.analytics.military_score_inference.arrival_assignment import ArrivalAssignment
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceSolution,
    InferenceSolutionAction,
)
from api.analytics.military_score_inference.ship_transfer_families import is_warship_arrival
from api.concepts.hulls import is_unknown_military_ship_sentinel_hull_id
from api.concepts.ship_build_military import warship_construction_envelope_2x
from api.models.components import Beam, Engine, Hull, Torpedo

INCOMING_WARSHIP_FLOOR_STOP_REASON = "incoming_warship_floor"


def fitting_incoming_warship_transfers(
    *,
    military_delta_2x: int,
    actions: Sequence[CandidateAction],
    load_counterparty_fleet: CounterpartyFleetLoader | None,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
    max_solutions: int,
) -> tuple[InferenceSolution, ...] | None:
    """One transfer solution per donor whose hull floor fits the military rise.

    Each solution takes one warship, so the caller must already know that one
    warship arrival meets the row's count columns. None means the caller should
    keep the existing search: no acquired warship, no usable donor ledger, or
    every known hull floor sits above the rise.
    """
    if load_counterparty_fleet is None or military_delta_2x <= 0 or max_solutions <= 0:
        return None
    acquired = [
        action
        for action in actions
        if is_warship_arrival(action) and action.counterparty_player_id is not None
    ]
    if not acquired:
        return None
    solutions: list[InferenceSolution] = []
    saw_donor_ships = False
    for action in sorted(acquired, key=lambda item: (item.counterparty_player_id or 0, item.id)):
        player_id = action.counterparty_player_id
        if player_id is None:
            continue
        fleet = load_counterparty_fleet(player_id)
        if fleet.status != "final" or not fleet.active_records:
            continue
        saw_donor_ships = True
        if not _donor_hull_floor_fits(
            fleet.active_records,
            military_delta_2x=military_delta_2x,
            hulls_by_id=hulls_by_id,
            engines_by_id=engines_by_id,
            beams_by_id=beams_by_id,
            torpedos_by_id=torpedos_by_id,
        ):
            continue
        solutions.append(
            InferenceSolution(
                objective_value=0,
                actions=(
                    InferenceSolutionAction(
                        action_id=action.id,
                        label=action.label,
                        count=1,
                        counterparty_player_id=player_id,
                        # The whole rise stays leftover: the hull floor names no value.
                        arrival=ArrivalAssignment(total_2x=0, records=()),
                    ),
                ),
                ship_first_family="mine_overshoot",
            )
        )
        if len(solutions) >= max_solutions:
            break
    if not saw_donor_ships or not solutions:
        return None
    return tuple(solutions)


def _donor_hull_floor_fits(
    records: tuple[FleetShipRecord, ...],
    *,
    military_delta_2x: int,
    hulls_by_id: Mapping[int, Hull],
    engines_by_id: Mapping[int, Engine],
    beams_by_id: Mapping[int, Beam],
    torpedos_by_id: Mapping[int, Torpedo],
) -> bool:
    hull_tables = dict(hulls_by_id)
    engine_tables = dict(engines_by_id)
    beam_tables = dict(beams_by_id)
    torpedo_tables = dict(torpedos_by_id)
    for record in records:
        if record.disposition != "active":
            continue
        hull_id = known_positive_component_id(record.fields.hull)
        if hull_id is None or is_unknown_military_ship_sentinel_hull_id(hull_id):
            continue
        envelope = warship_construction_envelope_2x(
            hulls_by_id=hull_tables,
            engines_by_id=engine_tables,
            beams_by_id=beam_tables,
            torpedos_by_id=torpedo_tables,
            buildable_hull_ids=frozenset({hull_id}),
        )
        if envelope is None:
            continue
        if envelope[0] <= military_delta_2x:
            return True
    return False
