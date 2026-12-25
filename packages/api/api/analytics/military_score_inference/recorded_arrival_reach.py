"""Whether a row can pay for its donors' recorded ships.

The cost of a row's added warships is a lower bound: it says what the row must at
least explain, not that some combination explains the row exactly.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import repeat

from api.analytics.military_score_inference.models import CandidateAction


def cheapest_warship_cost_2x(
    warship_arrivals: Sequence[CandidateAction],
    *,
    arrival_count: int,
    build_count: int,
    cheapest_build_2x: int | None,
) -> int | None:
    """Least military 2x that a row's added warships can have, or None when there is none.

    Exactly ``arrival_count`` of them arrived and the row built ``build_count``. The
    split is not varied, so the class of every arrival must be known:
    ``military_sat_admission`` refuses the other rows.

    Each build costs ``cheapest_build_2x``, which is None when the player has no legal
    warship. The arrivals are filled at least cost, each action giving at most its
    upper bound, from distinct records. A ship from an action without recorded values
    costs 0. None when the actions cannot fill the arrivals or a build has no price.
    """
    if build_count > 0 and cheapest_build_2x is None:
        return None
    ship_costs = sorted(
        cost for action in warship_arrivals for cost in _cheapest_ship_costs_2x(action)
    )
    if len(ship_costs) < arrival_count:
        return None
    return sum(ship_costs[:arrival_count]) + build_count * (cheapest_build_2x or 0)


def recorded_arrivals_are_affordable(cost_2x: int | None, *, window_top_2x: int) -> bool:
    """Whether warships of this least cost fit below the top of the row's solve window.

    Fighters moved to a starbase lower the score, and are not counted.
    """
    return cost_2x is not None and cost_2x <= window_top_2x


def _cheapest_ship_costs_2x(action: CandidateAction) -> Sequence[int]:
    """What each of the most ships this action can give costs at least."""
    if action.recorded_arrivals is None:
        return tuple(repeat(0, action.upper_bound))
    return sorted(record.values_2x[0] for record in action.recorded_arrivals.records)[
        : action.upper_bound
    ]
