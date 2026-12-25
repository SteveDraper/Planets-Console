"""Prefix step: admit fitting transfers on a row that one forced warship arrival explains.

The step reports an outcome. It updates the hold lists it is given and leaves
ladder status, the unsolved problem, and step diagnostics to the caller.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.incoming_warship_floor import (
    INCOMING_WARSHIP_FLOOR_STOP_REASON,
    fitting_incoming_warship_transfers,
)
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceSolution,
)
from api.analytics.military_score_inference.ranked_solution_buffer import (
    SolutionSignature,
    solution_signature,
)
from api.analytics.military_score_inference.ship_first_family import (
    admit_ship_first_ranked_solution,
    ship_first_rank_key,
)
from api.analytics.military_score_inference.ship_first_overshoot import (
    CatalogScoreLookups,
    ShipFirstOvershootPlan,
    leftover_military_2x,
    solve_window_top_2x,
)


@dataclass(frozen=True, slots=True)
class FloorOutcome:
    """Transfers admitted for an empty ship-build catalog.

    ``closes_tier`` is true when at least one transfer entered the hold.
    """

    admitted: tuple[InferenceSolution, ...]

    @property
    def closes_tier(self) -> bool:
        return bool(self.admitted)


def incoming_warship_floor_diagnostics(held_solution_count: int) -> dict[str, object]:
    """Diagnostics recorded when the floor closes the tier without a solve."""
    return {
        "stopped_reason": INCOMING_WARSHIP_FLOOR_STOP_REASON,
        "structural_hit_count": held_solution_count,
        "deterministicTime": 0.0,
        "solveWallSeconds": 0.0,
    }


def _one_forced_warship_arrival_meets_counts(
    observation: InferenceObservation, catalog: ActionCatalog
) -> bool:
    """Whether the row is +1/0 and its forced arrivals allow that warship.

    The catalog's warship cap is the most forced arrivals of that class. A catalog
    without transfer limits (``None``) names no forced arrival, so it does not qualify.
    """
    return (
        observation.warship_delta == 1
        and observation.freighter_delta == 0
        and catalog.acquired_warship_cap is not None
        and catalog.acquired_warship_cap >= 1
    )


def consider_incoming_warship_floor(
    *,
    observation: InferenceObservation,
    catalog: ActionCatalog,
    overlay: ShipFirstOvershootPlan | None,
    score_lookups: CatalogScoreLookups,
    merged_solutions: list[InferenceSolution],
    seen_signatures: set[SolutionSignature],
    overshoot_signatures: set[SolutionSignature],
    newly_admitted: list[InferenceSolution],
    max_solutions: int,
    on_admitted: Callable[[InferenceSolution], None] | None,
) -> FloorOutcome:
    """Admit fitting donor transfers when one forced warship arrival explains the row.

    The row's count columns must be +1/0, the catalog's warship cap must allow the
    arrival, and the catalog must have no ship builds. Any other row, or a row with
    no fitting donor, returns an empty outcome so the caller keeps the overshoot search.
    The donors closest to the observed change are admitted first, so none is announced
    and then dropped for a closer one.
    """
    if (
        overlay is None
        or catalog.ship_build_combos
        or not _one_forced_warship_arrival_meets_counts(observation, catalog)
    ):
        return FloorOutcome(())
    solutions = fitting_incoming_warship_transfers(
        catalog.aggregate_actions,
        military_delta_2x=observation.military_delta_2x,
        window_top_2x=solve_window_top_2x(observation, overlay),
    )

    def leftover_2x(held: InferenceSolution) -> int:
        return leftover_military_2x(held, observation, score_lookups)

    admitted: list[InferenceSolution] = []
    for solution in sorted(solutions, key=lambda held: ship_first_rank_key(held, leftover_2x)):
        if not admit_ship_first_ranked_solution(
            merged_solutions,
            seen_signatures,
            solution,
            max_solutions=max_solutions,
            leftover_2x=leftover_2x,
            on_admitted=on_admitted,
        ):
            continue
        newly_admitted.append(solution)
        overshoot_signatures.add(solution_signature(solution))
        admitted.append(solution)
    return FloorOutcome(tuple(admitted))
