"""Ship-first overshoot overlay for the mine-contaminated regime (design §3.10).

Runtime plan for prefix steps through the step flagged ``endsShipFirstPrefix``: military window
``observed + slack < explained <= observed + cap_2x``, not inference score band.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.hopeless_classifier import HopelessRowFacts
from api.analytics.military_score_inference.military_score_window import (
    ExactMilitaryScoreWindow,
    OvershootMilitaryScoreWindow,
    military_window_top_2x,
)
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceObservation,
    InferenceSolution,
    ShipBuildCombo,
)
from api.analytics.military_score_inference.prior_mining.mine_stock import owned_active_minefields
from api.analytics.military_score_inference.score_arithmetic import (
    catalog_explained_military_delta_2x,
)
from api.analytics.military_score_inference.worthwhile_remainder_bound import (
    worthwhile_remainder_bound_for_turn,
)
from api.models.game import TurnInfo

SHIP_FIRST_PREFIX_STOP_REASON = "ship_first_prefix"
PLANET_OR_STARBASE_POST_STEP_IDS = frozenset(
    {
        "modest_planet_defense",
        "admit_starbase_defense_posts",
    }
)

ShipFirstOvershootMode = Literal["off", "exact_then_overshoot", "overshoot_only"]


@dataclass(frozen=True)
class ShipFirstOvershootPlan:
    """In-regime prefix military window: exact then overshoot, or overshoot only."""

    mode: ShipFirstOvershootMode
    cap_2x: int | None
    overshoot_window_empty: bool

    @property
    def is_in_regime(self) -> bool:
        return self.mode != "off"

    @property
    def skip_leftover_0_exact(self) -> bool:
        return self.mode == "overshoot_only"

    @property
    def should_solve_overshoot(self) -> bool:
        return self.is_in_regime and not self.overshoot_window_empty and self.cap_2x is not None

    def overshoot_window(self) -> OvershootMilitaryScoreWindow:
        return OvershootMilitaryScoreWindow(cap_2x=self.cap_2x)


def current_turn_has_owner_minefields(turn: TurnInfo, player_id: int) -> bool:
    """Viewpoint-RST owner fields with ``units > 0`` (observed-stock floor evidence)."""
    return bool(owned_active_minefields(turn, player_id))


def resolve_ship_first_overshoot_plan(
    observation: InferenceObservation,
    turn: TurnInfo,
    *,
    hopeless_context: HopelessRowFacts | None,
) -> ShipFirstOvershootPlan:
    """Activate the overlay when current-turn owner fields, sticky, or N-window fire."""
    skip_leftover_0 = current_turn_has_owner_minefields(turn, observation.player_id)
    known_regime = False
    if hopeless_context is not None:
        known_regime = (
            hopeless_context.sticky_prior or hopeless_context.max_owner_minefield_units > 0
        )
    if not (skip_leftover_0 or known_regime):
        return ShipFirstOvershootPlan(
            mode="off",
            cap_2x=None,
            overshoot_window_empty=True,
        )
    mode: ShipFirstOvershootMode = "overshoot_only" if skip_leftover_0 else "exact_then_overshoot"
    bound = worthwhile_remainder_bound_for_turn(observation, turn)
    if bound is None:
        return ShipFirstOvershootPlan(
            mode=mode,
            cap_2x=None,
            overshoot_window_empty=True,
        )
    return ShipFirstOvershootPlan(
        mode=mode,
        cap_2x=bound.cap_2x,
        overshoot_window_empty=bound.overshoot_window_empty,
    )


def solve_window_top_2x(
    observation: InferenceObservation, plan: ShipFirstOvershootPlan | None
) -> int:
    """Highest military 2x total any solve of the row accepts: the overshoot window's, if solved."""
    solves_overshoot = plan is not None and plan.should_solve_overshoot
    return military_window_top_2x(
        plan.overshoot_window() if solves_overshoot else ExactMilitaryScoreWindow(),
        rhs=observation.military_delta_2x,
        slack=observation.military_partition_slack_2x,
    )


@dataclass(frozen=True)
class CatalogScoreLookups:
    """Action and ship-combo indexes for one catalog.

    Callers build this once per catalog and pass it into leftover scoring.
    """

    actions_by_id: Mapping[str, CandidateAction]
    combos_by_id: Mapping[str, ShipBuildCombo]


def catalog_score_lookups(catalog: ActionCatalog) -> CatalogScoreLookups:
    """Index ``catalog`` for military-score lookups."""
    return CatalogScoreLookups(
        actions_by_id={action.id: action for action in catalog.aggregate_actions},
        combos_by_id={combo.combo_id: combo for combo in catalog.ship_build_combos},
    )


def leftover_military_2x(
    solution: InferenceSolution,
    observation: InferenceObservation,
    lookups: CatalogScoreLookups,
) -> int:
    """Raw overshoot ``explained - observed`` in solver 2x (post-sort leftover)."""
    return (
        catalog_explained_military_delta_2x(
            solution,
            lookups.actions_by_id,
            lookups.combos_by_id,
        )
        - observation.military_delta_2x
    )
