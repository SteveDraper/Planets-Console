"""The prior fleet an accelerated segment solves with.

The reported host turn's fleet holds the ships built in the accelerated window
before it, and no fleet ledger covers them when that segment solves. The window's
own solutions stand in for the ledger.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from api.analytics.fleet.solution_option_sets import RankedShipBuilds, option_sets_by_slot
from api.analytics.fleet.types import FleetShipRecord
from api.analytics.military_score_inference.accelerated_segment_result import (
    AcceleratedSegmentResult,
)
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
    resolution_from_fleet_records,
)
from api.models.game import TurnInfo


def prior_fleet_for_segment(
    base: PriorTurnFleetTorpResolution | None,
    solved_segments: Sequence[AcceleratedSegmentResult],
    *,
    solve_turn: TurnInfo,
) -> PriorTurnFleetTorpResolution | None:
    """The prior fleet for the segment that follows ``solved_segments``.

    Warships the solved segments built replace ``base``'s torp overlay and max
    tech, under the same rules as a fleet ledger. ``records`` stays ``base``'s:
    they feed departures, SAT admission and roster pairing, which window ships do
    not take part in. They stay None when no ledger was loaded. Returns ``base``
    itself when no solved segment has a warship option set, or when ``base``'s
    overlay is disabled.
    """
    if base is not None and base.overlay is not None and not base.overlay.enabled:
        return base
    window_ships = [ship for solved in solved_segments for ship in _built_warships(solved)]
    if not window_ships:
        return base
    return replace(
        resolution_from_fleet_records(window_ships, catalog_turn=solve_turn),
        records=base.records if base is not None else None,
    )


def _built_warships(solved: AcceleratedSegmentResult) -> list[FleetShipRecord]:
    """One in-memory record per warship the segment built that some solution describes."""
    segment = solved.segment
    option_sets_by_ship = option_sets_by_slot(
        [
            RankedShipBuilds(rank_weight=solution.objective_value, ship_builds=solution.ship_builds)
            for solution in solved.result.solutions
        ],
        ship_class="warship",
        slot_count=segment.warship_delta,
    )
    return [
        FleetShipRecord(
            record_id=f"{segment.segment_id}:{ship_index}", build_option_sets=list(option_sets)
        )
        for ship_index, option_sets in enumerate(option_sets_by_ship)
        if option_sets
    ]
