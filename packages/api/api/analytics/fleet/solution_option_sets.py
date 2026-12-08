"""Turn ranked inference solutions into fleet build option sets, one tuple per ship slot.

Each solution lists the ships it says were built. Within one ship class, the nth
built ship of every solution describes the same slot, so a slot's option sets are
the distinct builds the solutions put there, best-ranked first.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from api.analytics.fleet.types import FleetBuildOptionSet, FleetShipClass
from api.analytics.military_score_inference.models import InferenceSolutionShipBuild
from api.analytics.military_score_inference.ship_build_combos import (
    is_generic_zero_military_score_combo_id,
)
from api.concepts.hulls import (
    is_generic_freighter_sentinel_hull_id,
    is_unknown_military_ship_sentinel_hull_id,
)


@dataclass(frozen=True)
class RankedShipBuilds:
    """The ships one inference solution built, with that solution's rank weight."""

    rank_weight: int
    ship_builds: tuple[InferenceSolutionShipBuild, ...]


def option_sets_by_slot(
    solutions: Sequence[RankedShipBuilds],
    *,
    ship_class: FleetShipClass,
    slot_count: int,
) -> list[tuple[FleetBuildOptionSet, ...]]:
    """Return exactly ``slot_count`` tuples of option sets for ships of one class.

    Option sets are ordered by rank weight, highest first; ties keep the order of
    ``solutions``. A combo appears once per slot, with its best weight. A solution
    with fewer ships than slots adds nothing to the later slots, so a slot that no
    solution reaches is empty.
    """
    best_by_combo_key_by_slot: list[dict[str, FleetBuildOptionSet]] = [
        {} for _ in range(slot_count)
    ]
    for solution in sorted(solutions, key=lambda ranked: ranked.rank_weight, reverse=True):
        ships = _option_set_per_ship(solution, ship_class=ship_class)
        for best_by_combo_key, option_set in zip(best_by_combo_key_by_slot, ships, strict=False):
            best_by_combo_key.setdefault(option_set.combo_id or option_set.label, option_set)
    return [tuple(best_by_combo_key.values()) for best_by_combo_key in best_by_combo_key_by_slot]


def fleet_build_option_set_from_inference_ship_build(
    ship_build: InferenceSolutionShipBuild,
    *,
    solution_rank_weight: int,
) -> FleetBuildOptionSet:
    """Map one inference solution ship build into a fleet build option set."""
    return FleetBuildOptionSet(
        combo_id=ship_build.combo_id or None,
        label=ship_build.label,
        solution_rank_weight=solution_rank_weight,
        hull_id=_resolved_fleet_hull_id(ship_build.hull_id),
        engine_id=_resolved_fleet_component_id(ship_build.engine_id),
        beam_id=_resolved_fleet_component_id(ship_build.beam_id),
        torp_id=_resolved_fleet_component_id(ship_build.torp_id),
        beam_count=ship_build.beam_count,
        launcher_count=ship_build.launcher_count,
    )


def _option_set_per_ship(
    solution: RankedShipBuilds,
    *,
    ship_class: FleetShipClass,
) -> list[FleetBuildOptionSet]:
    """One option set per ship of the class, repeating each build by its count."""
    ships: list[FleetBuildOptionSet] = []
    for ship_build in solution.ship_builds:
        if _inference_ship_build_class(ship_build) != ship_class:
            continue
        option_set = fleet_build_option_set_from_inference_ship_build(
            ship_build,
            solution_rank_weight=solution.rank_weight,
        )
        ships.extend([option_set] * ship_build.count)
    return ships


def _inference_ship_build_class(ship_build: InferenceSolutionShipBuild) -> FleetShipClass:
    if is_generic_zero_military_score_combo_id(ship_build.combo_id):
        return "freighter"
    return "warship"


def _resolved_fleet_component_id(component_id: int | None) -> int | None:
    """Map missing and non-positive solver component ids to unknown on fleet option sets."""
    return component_id if component_id is not None and component_id > 0 else None


def _resolved_fleet_hull_id(hull_id: int | None) -> int | None:
    """Preserve documented hull sentinels; resolve any other id as a component id.

    ``GENERIC_FREIGHTER_SENTINEL_HULL_ID`` (0) is a documented fleet/solver
    pseudo-id meaning "some freighter hull" -- not a host catalog id.
    ``UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID`` (-1) is a documented post-unsat
    residual pseudo-id meaning "some military ship" -- not a host catalog id.
    """
    if is_generic_freighter_sentinel_hull_id(hull_id) or is_unknown_military_ship_sentinel_hull_id(
        hull_id
    ):
        return hull_id
    return _resolved_fleet_component_id(hull_id)
