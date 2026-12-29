"""Mutable cross-tier state for one policy-ladder row run."""

from __future__ import annotations

from dataclasses import dataclass, field

from api.analytics.fleet.types import CounterpartyFleetLoader
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.catalog_reuse import ScoresCatalogReuse
from api.analytics.military_score_inference.hopeless_classifier import HopelessRowFacts
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.hull_collision_twins_asset import (
    HullCollisionTwinsAsset,
)
from api.analytics.military_score_inference.military_sat_admission import MilitarySatAdmission
from api.analytics.military_score_inference.models import (
    InferenceProblem,
    InferenceResult,
    InferenceSolution,
)
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PublicScoreboardPairing,
    departure_receivers,
)
from api.analytics.military_score_inference.search_effort import (
    RowSearchEffort,
    SearchEffortLimits,
)
from api.analytics.military_score_inference.ship_first_overshoot import ShipFirstOvershootPlan
from api.analytics.military_score_inference.solver import STATUS_NO_EXACT_SOLUTION
from api.analytics.military_score_inference.tier_policy import InferenceTierPolicyStep
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    DepartureReceiver,
    DonorLedgerCoverage,
)
from api.exceptions import InferenceSearchInvariantError


@dataclass
class PolicyLadderState:
    """Mutable cross-tier state for one policy-ladder row run."""

    policy_steps: tuple[InferenceTierPolicyStep, ...]
    # The row's effort limits, already applied to ``policy_steps``. None on a
    # ladder that runs on the wall clock.
    search_effort: SearchEffortLimits | None = None
    policy_steps_attempted: list[str] = field(default_factory=list)
    step_diagnostics: list[dict[str, object]] = field(default_factory=list)
    merged_solutions: list[InferenceSolution] = field(default_factory=list)
    seen_signatures: set[tuple[tuple[str, int], ...]] = field(default_factory=set)
    overshoot_signatures: set[tuple[tuple[str, int], ...]] = field(default_factory=set)
    catalog: ActionCatalog | None = None
    catalog_reuse: ScoresCatalogReuse = field(default_factory=ScoresCatalogReuse)
    problem: InferenceProblem | None = None
    last_status: str = STATUS_NO_EXACT_SOLUTION
    last_diagnostics: dict[str, object] = field(default_factory=dict)
    refused_result: InferenceResult | None = None
    sat_admission: MilitarySatAdmission | None = None
    scoreboard_pairing: PublicScoreboardPairing | None = None
    resolved_max_solutions: int = 20
    time_limited: bool = False
    # Whether an effort limit stopped any search of this row so far. Unlike
    # ``time_limited`` it covers every solve and is never cleared.
    search_cut_off: bool = False
    band_seeds: list[InferenceSolution] = field(default_factory=list)
    best_band_residual_2x: int | None = None
    prior_combo_ids: frozenset[str] | None = None
    prior_aggregate_action_ids: frozenset[str] | None = None
    ladder_early_stop_reason: str | None = None
    next_step_index: int = 0
    ladder_complete: bool = False
    cancelled: bool = False
    # Wall-clock anchor for batch whole-ladder budgets. Deferred until the first
    # dispatched tier so waiting_deps / queue delay does not burn SPA tier budgets.
    started_at: float | None = None
    # Deterministic time charged to this row. Queue wait does not increase it.
    search_effort_spent: float = 0.0
    # Solve wall charged to the hang fuse. Gaps between continues are not included.
    search_wall_seconds: float = 0.0
    resolved_mask: ResolvedHullCatalogMask | None = None
    load_counterparty_fleet: CounterpartyFleetLoader | None = None
    hull_collision_twins: HullCollisionTwinsAsset | None = None
    hull_collision_twins_path: str | None = None
    hull_collision_twins_fell_back: bool = False
    hull_collision_twins_loaded: bool = False
    hopeless_context: HopelessRowFacts | None = None
    ship_first_overshoot: ShipFirstOvershootPlan | None = None
    # A torpedo-free pass of this ladder reached its effort limit with nothing. Later passes
    # nearly always do too, and would leave the full search of their step no allowance.
    torpedo_free_pass_ran_out: bool = False

    def row_search_effort(self) -> RowSearchEffort:
        """What the finished row records: its ladder's level, and whether that cut it off."""
        if self.search_effort is None:
            raise InferenceSearchInvariantError(
                "a finished row's ladder has no search effort limits"
            )
        return RowSearchEffort(level=self.search_effort.level, is_cut_off=self.search_cut_off)

    @property
    def departure_receivers(self) -> tuple[DepartureReceiver, ...] | None:
        """The row's possible receivers, or None before admission classifies its pairing."""
        if self.scoreboard_pairing is None:
            return None
        return departure_receivers(self.scoreboard_pairing)

    @property
    def donor_ledgers(self) -> tuple[DonorLedgerCoverage, ...] | None:
        """Coverage of the row's donor ledgers, or None before a tier builds its catalog."""
        return None if self.catalog is None else self.catalog.donor_ledgers
