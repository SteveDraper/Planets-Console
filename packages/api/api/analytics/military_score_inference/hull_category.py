"""Inference hull categories for prior lookup.

A build has two categories. Its inference hull category comes from the hull's
slots and fitted weapons, and decides which hulls it is weighed against for how
often it is built. Its fitting category is the same unless an override says the
hull is fitted like another kind of ship, and decides its engine, weapon and slot
fill priors.
"""

from __future__ import annotations

from typing import Literal, get_args

from api.analytics.military_score_inference.hull_catalog_mask import EMPIRE_AGGREGATOR_HULL_ID
from api.models.components import Hull

InferenceHullCategory = Literal[
    "true_freighter",
    "alchemy_ship",
    "carrier",
    "battleship",
    "torpedo_ship",
    "beam_ship",
    "weaponless_hull",
    "utility",
]

INFERENCE_HULL_CATEGORIES: tuple[InferenceHullCategory, ...] = get_args(InferenceHullCategory)

BATTLESHIP_MASS_THRESHOLD = 200

# Hulls fitted unlike their slots suggest. The Aggregator's 2 fighter bays make
# it a carrier, but its interdiction field strength rises with warp speed, so it
# is fitted like a front-line warship with top engines.
FITTING_CATEGORY_OVERRIDES: dict[int, InferenceHullCategory] = {
    EMPIRE_AGGREGATOR_HULL_ID: "battleship",
}


def _is_alchemy_hull(hull: Hull) -> bool:
    return "alchemy" in hull.special.lower()


def resolve_inference_hull_category(
    hull: Hull,
    *,
    beam_count: int = 0,
    launcher_count: int = 0,
) -> InferenceHullCategory:
    """The category a hull's slots and fitted weapon counts give a build, for its build prior."""
    has_weapon_slots = hull.beams > 0 or hull.launchers > 0
    has_fighter_bays = hull.fighterbays > 0

    if not has_fighter_bays and hull.beams == 0 and hull.launchers == 0:
        return "true_freighter"

    if _is_alchemy_hull(hull):
        return "alchemy_ship"

    if has_fighter_bays:
        return "carrier"

    if has_weapon_slots and beam_count == 0 and launcher_count == 0:
        return "weaponless_hull"

    if hull.beams > 0 and hull.launchers > 0 and hull.mass > BATTLESHIP_MASS_THRESHOLD:
        return "battleship"

    if hull.launchers > 0:
        return "torpedo_ship"

    if hull.beams > 0:
        return "beam_ship"

    return "utility"


def resolve_fitting_hull_category(
    hull: Hull,
    *,
    beam_count: int = 0,
    launcher_count: int = 0,
) -> InferenceHullCategory:
    """The category whose engine, weapon and slot fill priors a build takes."""
    override = FITTING_CATEGORY_OVERRIDES.get(hull.id)
    if override is not None:
        return override
    return resolve_inference_hull_category(
        hull, beam_count=beam_count, launcher_count=launcher_count
    )


def possible_inference_hull_categories(hull: Hull) -> frozenset[InferenceHullCategory]:
    """Inference hull categories a build of this hull can take across its legal weapon fills.

    Category rules depend on fill only through empty versus armed, so the empty and
    fully armed fills cover every outcome.
    """
    return frozenset(
        {
            resolve_inference_hull_category(hull),
            resolve_inference_hull_category(
                hull, beam_count=hull.beams, launcher_count=hull.launchers
            ),
        }
    )


def slot_fill_pattern(
    hull: Hull,
    *,
    beam_count: int,
    launcher_count: int,
) -> str:
    """Return full or partial slot fill for component prior lookup."""
    beam_full = hull.beams == 0 or beam_count == hull.beams
    launcher_full = hull.launchers == 0 or launcher_count == hull.launchers
    if beam_full and launcher_full:
        return "full"
    return "partial"
