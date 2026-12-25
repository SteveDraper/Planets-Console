"""Bounded aggregate action catalog for military score build inference."""

from dataclasses import dataclass, field
from pathlib import Path

from api.analytics.fleet.types import CounterpartyFleetLoader, FleetShipRecord
from api.analytics.military_score_inference.aggregate_action_registry import (
    AggregateCatalogCaps,
    resolved_aggregate_cap,
)
from api.analytics.military_score_inference.aggregate_catalog_build import (
    build_aggregate_actions,
    residual_count_bound,
)
from api.analytics.military_score_inference.catalog_reuse import (
    ScoresCatalogReuse,
    ShipBuildComboSpace,
)
from api.analytics.military_score_inference.component_eligibility import (
    buildable_hull_ids_for_player,
    player_by_id,
    turn_catalog_context_for_policy_step,
)
from api.analytics.military_score_inference.donor_arrivals import DonorLedgerCoverage
from api.analytics.military_score_inference.fleet_torp_overlay import (
    FleetTorpOverlay,
    FleetTorpOverlayDiagnostics,
    admitted_torp_ids_for_policy_step,
    apply_torp_misalignment_penalties_to_catalog,
    build_fleet_torp_overlay_diagnostics,
    effective_fleet_torp_overlay,
)
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.idle_dock_pp import should_enforce_idle_dock_pp
from api.analytics.military_score_inference.military_score_window import (
    ExactMilitaryScoreWindow,
    MilitaryScoreWindow,
)
from api.analytics.military_score_inference.models import (
    DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD,
    CandidateAction,
    EffortSolveClip,
    InferenceObservation,
    InferenceProblem,
    ProbabilityBucket,
    ShipBuildCombo,
    WallSolveClip,
)
from api.analytics.military_score_inference.prior_weights_catalog import (
    PriorWeightsCatalog,
    PriorWeightsDiagnostics,
)
from api.analytics.military_score_inference.prior_weights_resolve import (
    resolve_prior_weights_catalog,
    ship_limit_band_key,
)
from api.analytics.military_score_inference.ranking_heuristics import (
    InferenceRankingHeuristics,
    TierOverflowBand,
    build_tier_aware_probability_buckets,
    transfer_family_probability_buckets,
)
from api.analytics.military_score_inference.scoring import starbase_fighter_score_delta_2x
from api.analytics.military_score_inference.ship_build_combos import (
    ShipBuildComboConfig,
    generate_ship_build_combos,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    ShipTransferCatalogFragment,
    build_ship_transfer_catalog_fragment,
    public_scoreboard_rows_from_scores,
)
from api.analytics.military_score_inference.tier_policy import (
    InferenceTierPolicyStep,
    compute_aggregate_admission_caps,
    resolve_fleet_inference_tuning,
    resolve_tier_policies,
)
from api.concepts.races import (
    evil_empire_free_starbase_fighters_per_host_turn,
    is_evil_empire,
)
from api.models.components import Beam, Engine, Hull, Torpedo
from api.models.game import TurnInfo
from api.models.player import Player

DEFAULT_INFERENCE_TIME_LIMIT_SECONDS = 20.0


@dataclass(frozen=True)
class ActionCatalogConfig(AggregateCatalogCaps):
    ship_build_combo_config: ShipBuildComboConfig | None = None


@dataclass(frozen=True)
class ActionCatalog:
    aggregate_actions: tuple[CandidateAction, ...]
    ship_build_combos: tuple[ShipBuildCombo, ...]
    probability_buckets_by_action_id: dict[str, tuple[ProbabilityBucket, ...]]
    policy_step_id: str = ""
    policy_step_index: int = 0
    ranking_heuristics: InferenceRankingHeuristics = field(
        default_factory=InferenceRankingHeuristics
    )
    admission_caps_by_action_id: dict[str, int] = field(default_factory=dict)
    tier_overflow_by_action_id: dict[str, TierOverflowBand] = field(default_factory=dict)
    prior_weights_diagnostics: PriorWeightsDiagnostics | None = None
    fleet_torp_overlay_diagnostics: FleetTorpOverlayDiagnostics | None = None
    near_best_objective_threshold: int = DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD
    enforce_idle_dock_pp_equality: bool = False
    prior_warship_departure_cap: int = 0
    prior_freighter_departure_cap: int = 0
    prior_departure_group_caps: dict[str, int] = field(default_factory=dict)
    acquired_warship_cap: int | None = None  # None = no cap; 0 = hard disallow
    acquired_freighter_cap: int | None = None
    acquired_ship_cap: int | None = None
    # Least military the row's added warships can have, with the arrivals this catalog
    # offers; None without a forced warship arrival or with one the donors cannot fill.
    cheapest_warship_cost_2x: int | None = None
    donor_ledgers: tuple[DonorLedgerCoverage, ...] = ()

    @property
    def catalog_size(self) -> int:
        return len(self.aggregate_actions) + len(self.ship_build_combos)

    def diagnostics(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "catalog_size": self.catalog_size,
            "aggregate_action_count": len(self.aggregate_actions),
            "ship_build_combo_count": len(self.ship_build_combos),
            "policy_step_id": self.policy_step_id,
            "policy_step_index": self.policy_step_index,
            "bucketed_action_count": sum(
                1
                for action in self.aggregate_actions
                if action.id in self.probability_buckets_by_action_id
            ),
            "nearBestObjectiveThreshold": self.near_best_objective_threshold,
        }
        if self.prior_weights_diagnostics is not None:
            payload["priorWeights"] = self.prior_weights_diagnostics.to_payload()
        if self.fleet_torp_overlay_diagnostics is not None:
            payload["fleetTorpOverlay"] = self.fleet_torp_overlay_diagnostics.to_payload()
        return payload


def build_inference_problem(
    observation: InferenceObservation,
    catalog: ActionCatalog,
    *,
    race_id: int | None = None,
    max_solutions: int | None = None,
    time_limit_seconds: float = DEFAULT_INFERENCE_TIME_LIMIT_SECONDS,
    solve_clip: EffortSolveClip | WallSolveClip | None = None,
    military_score_window: MilitaryScoreWindow | None = None,
) -> InferenceProblem:
    return InferenceProblem(
        observation=observation,
        aggregate_actions=catalog.aggregate_actions,
        race_id=race_id,
        ship_build_combos=catalog.ship_build_combos,
        policy_step_id=catalog.policy_step_id,
        policy_step_index=catalog.policy_step_index,
        probability_buckets_by_action_id=catalog.probability_buckets_by_action_id,
        max_solutions=20 if max_solutions is None else max_solutions,
        time_limit_seconds=time_limit_seconds,
        solve_clip=solve_clip,
        military_score_window=military_score_window
        if military_score_window is not None
        else ExactMilitaryScoreWindow(),
        ranking_heuristics=catalog.ranking_heuristics,
        admission_caps_by_action_id=catalog.admission_caps_by_action_id,
        tier_overflow_by_action_id=catalog.tier_overflow_by_action_id,
        near_best_objective_threshold=catalog.near_best_objective_threshold,
        enforce_idle_dock_pp_equality=catalog.enforce_idle_dock_pp_equality,
        prior_warship_departure_cap=catalog.prior_warship_departure_cap,
        prior_freighter_departure_cap=catalog.prior_freighter_departure_cap,
        prior_departure_group_caps=catalog.prior_departure_group_caps,
        acquired_warship_cap=catalog.acquired_warship_cap,
        acquired_freighter_cap=catalog.acquired_freighter_cap,
        acquired_ship_cap=catalog.acquired_ship_cap,
    )


def build_action_catalog_from_turn(
    observation: InferenceObservation,
    turn: TurnInfo,
    *,
    config: ActionCatalogConfig | None = None,
    policy_step: InferenceTierPolicyStep | None = None,
    policy_step_index: int = 0,
    resolved_mask: ResolvedHullCatalogMask | None = None,
    prior_weights_base_dir: Path | None = None,
    fleet_torp_overlay: FleetTorpOverlay | None = None,
    prior_fleet_records: tuple[FleetShipRecord, ...] = (),
    catalog_reuse: ScoresCatalogReuse | None = None,
    load_counterparty_fleet: CounterpartyFleetLoader | None = None,
    window_top_2x: int | None = None,
) -> ActionCatalog:
    """Build one policy step's catalog; ``build_action_catalog`` explains the donor inputs."""
    resolved_policy_step = policy_step
    if resolved_policy_step is None:
        resolved_policy_step = resolve_tier_policies()[0]
    catalog_context = turn_catalog_context_for_policy_step(
        turn,
        observation.player_id,
        resolved_policy_step,
        resolved_mask=resolved_mask,
    )
    player = player_by_id(turn, observation.player_id)
    generic_freighter_hull_ids = _generic_solver_freighter_hull_ids(
        catalog_context.hulls_by_id,
        catalog_context.buildable_hull_ids,
    )

    def load_prior_weights() -> PriorWeightsCatalog:
        return resolve_prior_weights_catalog(
            observation,
            turn.settings,
            race_id=player.raceid,
            buildable_hull_ids=catalog_context.buildable_hull_ids,
            hulls_by_id=catalog_context.hulls_by_id,
            generic_freighter_hull_ids=generic_freighter_hull_ids,
            eligible_engine_ids=catalog_context.eligible_engine_ids,
            eligible_beam_ids=catalog_context.eligible_beam_ids,
            eligible_torp_ids=catalog_context.eligible_torp_ids,
            base_dir=prior_weights_base_dir,
        )

    if catalog_reuse is None:
        prior_catalog = load_prior_weights()
    else:
        prior_catalog = catalog_reuse.prior_weights_catalog(
            race_id=player.raceid,
            buildable_hull_ids=catalog_context.buildable_hull_ids,
            generic_freighter_hull_ids=generic_freighter_hull_ids,
            eligible_engine_ids=catalog_context.eligible_engine_ids,
            eligible_beam_ids=catalog_context.eligible_beam_ids,
            eligible_torp_ids=catalog_context.eligible_torp_ids,
            ship_limit_band=ship_limit_band_key(observation),
            base_dir=prior_weights_base_dir,
            build=load_prior_weights,
        )
    return build_action_catalog(
        observation,
        hulls_by_id=catalog_context.hulls_by_id,
        engines_by_id=catalog_context.engines_by_id,
        beams_by_id=catalog_context.beams_by_id,
        torpedos_by_id=catalog_context.torpedos_by_id,
        buildable_hull_ids=catalog_context.buildable_hull_ids,
        eligible_engine_ids=catalog_context.eligible_engine_ids,
        eligible_beam_ids=catalog_context.eligible_beam_ids,
        eligible_torp_ids=catalog_context.eligible_torp_ids,
        config=config,
        prior_catalog=prior_catalog,
        turn=turn,
        player=player,
        policy_step=resolved_policy_step,
        policy_step_index=policy_step_index,
        policy_steps=resolve_tier_policies(),
        fleet_torp_overlay=fleet_torp_overlay,
        prior_fleet_records=prior_fleet_records,
        catalog_reuse=catalog_reuse,
        player_hull_ids=buildable_hull_ids_for_player(
            turn, observation.player_id, resolved_mask=resolved_mask
        ),
        load_counterparty_fleet=load_counterparty_fleet,
        window_top_2x=window_top_2x,
    )


def _generic_solver_freighter_hull_ids(
    hulls_by_id: dict[int, Hull],
    buildable_hull_ids: frozenset[int],
) -> frozenset[int]:
    """True freighter hulls collapsed into the solver's generic freighter combo."""
    return frozenset(
        hull_id
        for hull_id in buildable_hull_ids
        if (hull := hulls_by_id.get(hull_id)) is not None
        and hull.fighterbays == 0
        and hull.launchers == 0
        and hull.beams == 0
    )


def build_action_catalog(
    observation: InferenceObservation,
    *,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
    buildable_hull_ids: frozenset[int],
    eligible_engine_ids: frozenset[int],
    eligible_beam_ids: frozenset[int],
    eligible_torp_ids: frozenset[int],
    prior_catalog: PriorWeightsCatalog,
    config: ActionCatalogConfig | None = None,
    turn: TurnInfo | None = None,
    player: Player | None = None,
    policy_step: InferenceTierPolicyStep | None = None,
    policy_step_index: int = 0,
    policy_steps: tuple[InferenceTierPolicyStep, ...] | None = None,
    fleet_torp_overlay: FleetTorpOverlay | None = None,
    prior_fleet_records: tuple[FleetShipRecord, ...] = (),
    catalog_reuse: ScoresCatalogReuse | None = None,
    player_hull_ids: frozenset[int] | None = None,
    load_counterparty_fleet: CounterpartyFleetLoader | None = None,
    window_top_2x: int | None = None,
) -> ActionCatalog:
    """Build one policy step's catalog.

    ``load_counterparty_fleet`` reads the donors' ledgers for the warships they may have
    given. ``player_hull_ids`` are all the hulls the player can build, by default this
    step's, and ``window_top_2x`` is the highest total the row's solve accepts, by
    default the top of the exact window. Both decide whether the row can afford a
    recorded ship.
    """
    resolved_policy_step = policy_step or resolve_tier_policies()[-1]
    catalog_config = config or ActionCatalogConfig()
    if turn is not None and player is None:
        player = player_by_id(turn, observation.player_id)
    prior_diagnostics = prior_catalog.diagnostics
    resolved_overlay = effective_fleet_torp_overlay(fleet_torp_overlay)
    fleet_tuning = resolve_fleet_inference_tuning()
    policy_ladder = policy_steps or resolve_tier_policies()
    admission_step_index = next(
        (index for index, step in enumerate(policy_ladder) if step.id == resolved_policy_step.id),
        policy_step_index,
    )
    admitted_torp_ids = admitted_torp_ids_for_policy_step(
        policy_step=resolved_policy_step,
        policy_step_index=admission_step_index,
        policy_steps=policy_ladder,
        eligible_torp_ids=eligible_torp_ids,
        overlay=resolved_overlay,
    )

    aggregate_actions, probability_buckets = build_aggregate_actions(
        observation,
        catalog_config,
        torpedos_by_id,
        eligible_torp_ids,
        resolved_policy_step.aggregate_allowlist,
        prior_catalog,
        admitted_torp_ids=admitted_torp_ids,
    )
    kept_actions: list[CandidateAction] = list(aggregate_actions)
    if turn is not None and player is not None:
        kept_actions.extend(
            _evil_empire_free_starbase_fighter_actions(
                observation,
                turn,
                catalog_config,
                player,
            )
        )
    peer_rows = (
        public_scoreboard_rows_from_scores(
            turn.scores,
            this_player_id=observation.player_id,
            turn=turn,
        )
        if turn is not None
        else ()
    )

    def load_transfer_fragment() -> ShipTransferCatalogFragment:
        return build_ship_transfer_catalog_fragment(
            observation,
            peer_rows=peer_rows,
            prior_fleet_records=prior_fleet_records,
            this_turn_ships=turn.ships if turn is not None else (),
            hulls_by_id=hulls_by_id,
            engines_by_id=engines_by_id,
            beams_by_id=beams_by_id,
            torpedos_by_id=torpedos_by_id,
            buildable_hull_ids=(buildable_hull_ids if player_hull_ids is None else player_hull_ids),
            settings=turn.settings if turn is not None else None,
            load_counterparty_fleet=load_counterparty_fleet,
            window_top_2x=window_top_2x,
        )

    if catalog_reuse is None:
        transfer_fragment = load_transfer_fragment()
    else:
        transfer_fragment = catalog_reuse.ship_transfer_fragment(
            prior_fleet_records=prior_fleet_records,
            observation=observation,
            build=load_transfer_fragment,
        )
    kept_actions.extend(transfer_fragment.actions)
    idle_dock = False
    if turn is not None:
        idle_dock = should_enforce_idle_dock_pp(
            observation,
            turn.settings,
            is_after_ship_limit=observation.is_after_ship_limit,
        )

    ranking_heuristics = InferenceRankingHeuristics()
    for action in transfer_fragment.actions:
        probability_buckets[action.id] = transfer_family_probability_buckets(
            action.upper_bound,
            ranking_heuristics,
        )
    admission_caps_raw = compute_aggregate_admission_caps(policy_ladder, policy_step_index)
    admission_caps_by_action_id: dict[str, int] = {}
    tier_overflow_by_action_id: dict[str, TierOverflowBand] = {}
    for action in kept_actions:
        if action.id not in probability_buckets:
            continue
        admission_cap = resolved_aggregate_cap(action.id, admission_caps_raw)
        buckets, overflow_band = build_tier_aware_probability_buckets(
            probability_buckets[action.id],
            admission_cap=admission_cap,
            current_cap=action.upper_bound,
            overflow_marginal_weight=ranking_heuristics.tier_overflow_marginal_weight,
        )
        probability_buckets[action.id] = buckets
        if admission_cap is not None:
            admission_caps_by_action_id[action.id] = admission_cap
        if overflow_band is not None:
            tier_overflow_by_action_id[action.id] = overflow_band

    probability_buckets = apply_torp_misalignment_penalties_to_catalog(
        probability_buckets,
        overlay=resolved_overlay,
        tuning=fleet_tuning,
    )
    fleet_overlay_diagnostics = build_fleet_torp_overlay_diagnostics(
        overlay=resolved_overlay,
        tuning=fleet_tuning,
        policy_step=resolved_policy_step,
        admitted_torp_ids=admitted_torp_ids,
    )

    combo_config = catalog_config.ship_build_combo_config or ShipBuildComboConfig()

    def generate_combos(
        retained: tuple[ShipBuildCombo, ...] | None,
    ) -> tuple[ShipBuildCombo, ...]:
        return generate_ship_build_combos(
            observation,
            hulls_by_id=hulls_by_id,
            engines_by_id=engines_by_id,
            beams_by_id=beams_by_id,
            torpedos_by_id=torpedos_by_id,
            buildable_hull_ids=buildable_hull_ids,
            eligible_engine_ids=eligible_engine_ids,
            eligible_beam_ids=eligible_beam_ids,
            eligible_torp_ids=eligible_torp_ids,
            config=combo_config,
            prior_catalog=prior_catalog,
            beam_slot_counts=resolved_policy_step.beam_slot_counts,
            extra_warship_capacity=transfer_fragment.extra_warship_capacity,
            extra_freighter_capacity=transfer_fragment.extra_freighter_capacity,
            reserved_incoming_warships=transfer_fragment.reserved_incoming_warships,
            reserved_incoming_freighters=transfer_fragment.reserved_incoming_freighters,
            retained_combos=retained,
        )

    if catalog_reuse is None:
        ship_build_combos = generate_combos(None)
    else:
        ship_build_combos = catalog_reuse.ship_build_combos(
            ShipBuildComboSpace(
                buildable_hull_ids=buildable_hull_ids,
                eligible_engine_ids=eligible_engine_ids,
                eligible_beam_ids=eligible_beam_ids,
                eligible_torp_ids=eligible_torp_ids,
                beam_slot_counts=resolved_policy_step.beam_slot_counts,
                launcher_slot_counts=resolved_policy_step.launcher_slot_counts,
                extra_warship_capacity=transfer_fragment.extra_warship_capacity,
                extra_freighter_capacity=transfer_fragment.extra_freighter_capacity,
                reserved_incoming_warships=transfer_fragment.reserved_incoming_warships,
                reserved_incoming_freighters=transfer_fragment.reserved_incoming_freighters,
                warship_delta=observation.warship_delta,
                freighter_delta=observation.freighter_delta,
                starbases_owned=observation.starbases_owned,
                military_delta_2x=observation.military_delta_2x,
                max_aggregate_residual_when_ship_builds=(
                    combo_config.max_aggregate_residual_when_ship_builds
                ),
            ),
            generate_combos,
        )

    return ActionCatalog(
        aggregate_actions=tuple(kept_actions),
        ship_build_combos=ship_build_combos,
        probability_buckets_by_action_id=probability_buckets,
        policy_step_id=resolved_policy_step.id,
        policy_step_index=policy_step_index,
        ranking_heuristics=ranking_heuristics,
        admission_caps_by_action_id=admission_caps_by_action_id,
        tier_overflow_by_action_id=tier_overflow_by_action_id,
        prior_weights_diagnostics=prior_diagnostics,
        fleet_torp_overlay_diagnostics=fleet_overlay_diagnostics,
        near_best_objective_threshold=resolved_policy_step.near_best_objective_threshold,
        enforce_idle_dock_pp_equality=idle_dock,
        prior_warship_departure_cap=transfer_fragment.prior_warship_departure_cap,
        prior_freighter_departure_cap=transfer_fragment.prior_freighter_departure_cap,
        prior_departure_group_caps=transfer_fragment.prior_departure_group_caps,
        acquired_warship_cap=transfer_fragment.acquired_warship_cap,
        acquired_freighter_cap=transfer_fragment.acquired_freighter_cap,
        acquired_ship_cap=transfer_fragment.acquired_ship_cap,
        cheapest_warship_cost_2x=transfer_fragment.cheapest_warship_cost_2x,
        donor_ledgers=transfer_fragment.donor_ledgers,
    )


def _evil_empire_free_starbase_fighter_actions(
    observation: InferenceObservation,
    turn: TurnInfo,
    config: ActionCatalogConfig,
    player: Player,
) -> list[CandidateAction]:
    """High-probability free starbase fighters for Evil Empire when resources allow.

    Per-turn military-score explanation can attribute at most one host turn of
    free production: settings rate times owned starbases (including mining
    stations counted as starbases). Residual score and configured fighter caps
    may still clip that theoretical max.
    """
    if not is_evil_empire(player.raceid):
        return []

    free_per_host_turn = evil_empire_free_starbase_fighters_per_host_turn(turn.settings)
    if free_per_host_turn <= 0 or observation.starbases_owned <= 0:
        return []

    one_host_turn_cap = free_per_host_turn * observation.starbases_owned
    count_upper = min(
        residual_count_bound(
            observation,
            starbase_fighter_score_delta_2x(),
            config.max_starbase_fighters,
        ),
        one_host_turn_cap,
    )
    if count_upper <= 0:
        return []

    return [
        CandidateAction(
            id="evil_empire_free_starbase_fighters",
            label="Evil Empire free starbase fighters (likely)",
            score_delta_2x=starbase_fighter_score_delta_2x(),
            upper_bound=count_upper,
        )
    ]
