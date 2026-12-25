"""Incoming warship transfers named by the donors' recorded ships.

For a row that one forced warship arrival explains, each donor with a recorded ship
that fits the row's solve window is a possible transfer. What the ship leaves
unexplained stays leftover. Torpedo counts are not fitted onto those ships.
``incoming_warship_floor_step`` decides which rows qualify.
"""

from __future__ import annotations

from collections.abc import Sequence

from api.analytics.military_score_inference.arrival_assignment import (
    CountedArrival,
    assign_arrivals,
)
from api.analytics.military_score_inference.military_totals import MilitaryTotals
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceSolution,
    InferenceSolutionAction,
)
from api.analytics.military_score_inference.ship_transfer_families import is_warship_arrival

INCOMING_WARSHIP_FLOOR_STOP_REASON = "incoming_warship_floor"


def fitting_incoming_warship_transfers(
    actions: Sequence[CandidateAction],
    *,
    military_delta_2x: int,
    window_top_2x: int,
) -> tuple[InferenceSolution, ...]:
    """One transfer solution per donor with a recorded ship that fits, in donor order.

    A ship fits when its value is from 1 to ``window_top_2x``, and the donor's value
    closest to the military change is the one stored. A donor on the interval names no
    ship, so it gives no solution. Each solution takes one warship, so the caller must
    already know that one warship arrival meets the row's count columns.
    """
    recorded = [
        action
        for action in actions
        if is_warship_arrival(action) and action.recorded_arrivals is not None
    ]
    solutions: list[InferenceSolution] = []
    for action in sorted(recorded, key=lambda item: (item.counterparty_player_id or 0, item.id)):
        arrivals = assign_arrivals(
            (CountedArrival.of(action, 1),),
            other_totals=MilitaryTotals.of((0,)),
            window_lower=1,
            window_upper=window_top_2x,
            observed_2x=military_delta_2x,
        )
        if arrivals is None:
            continue
        solutions.append(
            InferenceSolution(
                objective_value=0,
                actions=(
                    InferenceSolutionAction(
                        action_id=action.id,
                        label=action.label,
                        count=1,
                        counterparty_player_id=action.counterparty_player_id,
                        arrival=arrivals[action.id],
                    ),
                ),
                ship_first_family="mine_overshoot",
            )
        )
    return tuple(solutions)
