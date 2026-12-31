"""Baseline-only ensure: resolve baseline turn, infer, persist floor aggregate."""

from __future__ import annotations

import logging
import time
from dataclasses import replace

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_types import ExportScope
from api.analytics.homeworld_locator.baseline import infer_homeworld_baseline_candidates
from api.analytics.homeworld_locator.compute_services import (
    HomeworldLocatorComputeServices,
    resolve_homeworld_services,
)
from api.analytics.homeworld_locator.constants import (
    HOMEWORLD_BASELINE_ALGORITHM_VERSION,
    HOMEWORLD_EVIDENCE_ALGORITHM_VERSION,
    LAYOUT_PRIOR_ALGORITHM_VERSION,
)
from api.analytics.homeworld_locator.evidence_ensure import (
    ensure_evidence_floor_algorithm_current,
    evidence_aggregate_at_shell_turn,
)
from api.analytics.homeworld_locator.evidence_refine import (
    apply_definite_keyed_candidate_culls,
    candidate_planet_ids_from_records,
    refine_homeworld_evidence_aggregate,
)
from api.analytics.homeworld_locator.evidence_refine_report import build_baseline_report
from api.analytics.homeworld_locator.evidence_refine_timing_history import record_baseline_report
from api.analytics.homeworld_locator.fleet_age_observation import (
    read_fleet_age_observation,
    stored_observed_generation,
)
from api.analytics.homeworld_locator.layout_prior import (
    apply_layout_prior_most_probable,
    layout_prior_evidence_fingerprint,
    layout_prior_input_fingerprint,
)
from api.analytics.homeworld_locator.location_evidence import baseline_profile_location_provenances
from api.analytics.homeworld_locator.materialize_from_provenances import (
    derive_candidates_from_merged_evidence,
)
from api.analytics.homeworld_locator.merge_above_read import merge_homeworld_evidence_above_read
from api.analytics.homeworld_locator.models import CONFIDENCE_DEFINITE
from api.analytics.homeworld_locator.origin_distance_evidence_policy import (
    effective_origin_distance_observations,
)
from api.analytics.homeworld_locator.ownership_refine import apply_unique_owner_orphan_bind
from api.analytics.homeworld_locator.sector_partition import build_homeworld_sector_partition
from api.analytics.homeworld_locator.types import (
    HomeworldBaselineEnsureResult,
    HomeworldCandidateRecord,
    HomeworldCandidateView,
    HomeworldEvidenceAggregate,
    HomeworldLocatorGameState,
    candidate_records_from_inferred,
    empty_candidate_view,
    ensure_candidates_for_asserted_locations,
)
from api.analytics.turn_roster import players_by_id, race_id_by_owner_slot
from api.concepts.homeworld_layout import (
    homeworld_locator_inactive_reason,
    homeworld_settings_fingerprint,
    is_homeworld_locator_available,
)
from api.concepts.visibility_coverage import planet_scan_origins, visibility_owner_ids
from api.config import get_config
from api.exceptions import DiscardedWorkRefused, ValidationError
from api.models.game import TurnInfo
from api.services.game_service import GameService

logger = logging.getLogger(__name__)


def _starbase_planet_ids(turn: TurnInfo) -> set[int]:
    return {starbase.planetid for starbase in turn.starbases}


def _player_count(turn: TurnInfo) -> int:
    return len(players_by_id(turn))


def _floor_aggregate_with_baseline_ownership(
    services: HomeworldLocatorComputeServices,
    *,
    baseline_turn: int,
    baseline_turn_info: TurnInfo,
    candidates: tuple[HomeworldCandidateRecord, ...],
) -> HomeworldEvidenceAggregate:
    """Seed the baseline floor, then run one evidence refine on that same turn.

    Refine is skipped when shell == baseline (the DAG does not ensure turn 1 as a
    refine node). Ownership accumulate -- including preferred-candidate ownership
    on the viewpoint definite HW -- must therefore run as part of floor write so
    overlay ``isPinned`` can unique-resolve that slot on turn 1. The floor reads
    the fleet-age change clock, then every roster player's on-disk ledger at the
    baseline turn for ship ages, and stores the clock generation it read.
    """
    observation = read_fleet_age_observation(services, turn=baseline_turn_info)
    observed_generation = stored_observed_generation(observation, None)
    stub = HomeworldEvidenceAggregate(
        turn=baseline_turn,
        baseline_turn=baseline_turn,
        fleet_age_observed_generation=observed_generation,
        location_provenances=baseline_profile_location_provenances(
            baseline_turn=baseline_turn,
            definite_planet_ids=tuple(
                row.planet_id for row in candidates if row.confidence_tier == CONFIDENCE_DEFINITE
            ),
        ),
        evidence_algorithm_version=HOMEWORLD_EVIDENCE_ALGORITHM_VERSION,
    )
    return refine_homeworld_evidence_aggregate(
        stub,
        turn=baseline_turn_info,
        candidates=candidates,
        candidate_planet_ids_set=candidate_planet_ids_from_records(candidates),
        planets_by_id={planet.id: planet for planet in baseline_turn_info.planets},
        load_turn=services.load_turn,
        fleet_age_input_stamp=observation.stamp,
        fleet_age_observed_generation=observed_generation,
    ).aggregate


def _durable_viewpoint_perspective(
    services: HomeworldLocatorComputeServices,
    *,
    viewpoint_player_id: int,
) -> int:
    """Resolve the shell storage slot for the viewpoint player.

    Prefer ``GameService.perspective_for_player_id`` when a ``GameInfo`` roster is
    available; it must agree with the compute-scope ``services.perspective`` used
    for persistence paths. Otherwise the turn was loaded for that shell slot, so
    ``services.perspective`` is authoritative.
    """
    if services.game_info is not None:
        mapped = GameService.perspective_for_player_id(
            services.game_info, viewpoint_player_id, services.game_id
        )
        if mapped != services.perspective:
            raise ValidationError(
                f"viewpoint player id {viewpoint_player_id} maps to perspective "
                f"{mapped} for game {services.game_id}, but compute scope is "
                f"perspective {services.perspective}",
                client_detail=(
                    "Homeworlds could not be worked out for this viewpoint. "
                    "The server log has the details."
                ),
            )
        return mapped
    return services.perspective


def resolve_baseline_turn(
    services: HomeworldLocatorComputeServices,
) -> tuple[TurnInfo, int, bool]:
    """Prefer stored turn 1; else the earliest stored turn (degraded).

    Returns ``(turn, baseline_turn_number, baseline_degraded)``. Reads storage
    only and never fetches; :func:`needs_baseline_recompute` reopens a degraded
    baseline once turn 1 is stored.
    """
    turn_one = services.load_turn(1)
    if turn_one is not None:
        return turn_one, 1, False

    stored = services.list_stored_turns()
    if not stored:
        raise ValidationError(
            "homeworld locator baseline requires at least one stored turn for the perspective"
        )
    earliest = min(stored)
    turn = services.load_turn(earliest)
    if turn is None:
        raise ValidationError(f"stored baseline turn {earliest} could not be loaded")
    return turn, earliest, earliest != 1


def needs_baseline_recompute(
    services: HomeworldLocatorComputeServices,
    *,
    settings_fingerprint: tuple[object, ...],
) -> bool:
    """True when missing floor, settings changed, algo bump, or turn 1 after degraded."""
    state = services.persistence.get_game_state(services.game_id)
    if state is None:
        return True
    if not services.persistence.has_baseline_floor(services.game_id, services.perspective):
        return True
    if state.settings_fingerprint != settings_fingerprint:
        return True
    if state.baseline_algorithm_version != HOMEWORLD_BASELINE_ALGORITHM_VERSION:
        return True
    if state.baseline_degraded and services.load_turn(1) is not None:
        return True
    return False


def compute_homeworld_baseline(
    ctx: AnalyticQueryContext,
    *,
    shell_turn: TurnInfo | None = None,
) -> HomeworldBaselineEnsureResult:
    """Compute baseline game-global + floor aggregate without a durable write.

    Orchestrator ``run_homeworld_baseline`` uses this so ``PersistencePolicy.persist``
    owns the write after epoch checks. Map/table/export call
    :func:`ensure_homeworld_baseline`, which computes then persists.

    The floor is one evidence-refine step on the baseline turn (preferred-candidate
    / nearby ownership, origin-distance, single-SB) so shell == baseline does not
    skip ownership accumulate. See ``_floor_aggregate_with_baseline_ownership``.

    The baseline turn comes from :func:`resolve_baseline_turn`, which reads stored
    turns only.
    """
    services = resolve_homeworld_services(ctx)
    total_t0 = time.perf_counter()
    settings_source = shell_turn if shell_turn is not None else None
    if settings_source is None:
        # Fingerprint from any stored turn; prefer earliest for stability.
        stored = services.list_stored_turns()
        if not stored:
            raise ValidationError("homeworld locator ensure requires a stored turn")
        settings_source = services.load_turn(min(stored))
        if settings_source is None:
            raise ValidationError("homeworld locator ensure could not load a settings turn")

    if not is_homeworld_locator_available(settings_source.settings):
        raise ValidationError("homeworld locator is inactive for this game")

    fingerprint = homeworld_settings_fingerprint(settings_source.settings)
    if not needs_baseline_recompute(services, settings_fingerprint=fingerprint):
        state = services.persistence.get_game_state(services.game_id)
        if state is None:
            raise ValidationError(
                "homeworld locator game-global state missing after satisfaction probe"
            )
        floor = services.persistence.get_evidence_aggregate(
            services.game_id, services.perspective, state.baseline_turn
        )
        if floor is None:
            raise ValidationError(
                "homeworld locator floor aggregate missing after satisfaction probe"
            )
        record_baseline_report(
            build_baseline_report(
                game_id=services.game_id,
                perspective=services.perspective,
                baseline_turn=state.baseline_turn,
                recomputed=False,
                candidate_count=len(state.candidates),
                infer_ms=0.0,
                total_ms=(time.perf_counter() - total_t0) * 1000.0,
            )
        )
        return HomeworldBaselineEnsureResult(
            game_state=state,
            floor_aggregate=floor,
            recomputed=False,
        )

    baseline_turn_info, baseline_turn, degraded = resolve_baseline_turn(services)
    existing = services.persistence.get_game_state(services.game_id)
    hw_cfg = get_config().homeworld_locator
    min_clans = hw_cfg.min_baseline_clans
    # Ownership matching uses Player.id; durable candidates use the shell slot.
    viewpoint_player = baseline_turn_info.player
    viewpoint_perspective = _durable_viewpoint_perspective(
        services,
        viewpoint_player_id=viewpoint_player.id,
    )
    owner_ids = visibility_owner_ids(viewpoint_player.id, baseline_turn_info.relations)
    scan_origins = planet_scan_origins(
        baseline_turn_info.planets,
        baseline_turn_info.ships,
        baseline_turn_info.hulls,
        owner_ids,
        planet_scan_range=float(baseline_turn_info.settings.planetscanrange),
    )
    infer_t0 = time.perf_counter()
    inferred = infer_homeworld_baseline_candidates(
        baseline_turn_info.planets,
        settings=baseline_turn_info.settings,
        viewpoint_player_id=viewpoint_player.id,
        viewpoint_perspective=viewpoint_perspective,
        viewpoint_race_id=viewpoint_player.raceid,
        player_count=_player_count(baseline_turn_info),
        starbase_planet_ids=_starbase_planet_ids(baseline_turn_info),
        min_baseline_clans=min_clans,
        scan_origins=scan_origins,
        nebulas=baseline_turn_info.nebulas,
        cluster_fow_density_credit_multiplier=hw_cfg.cluster_fow_density_credit_multiplier,
    )
    infer_ms = (time.perf_counter() - infer_t0) * 1000.0
    asserted_locations = existing.asserted_location_provenances if existing is not None else ()
    candidates = ensure_candidates_for_asserted_locations(
        inferred=candidate_records_from_inferred(inferred),
        asserted_location_provenances=asserted_locations,
    )
    state = HomeworldLocatorGameState(
        candidates=candidates,
        baseline_turn=baseline_turn,
        baseline_degraded=degraded,
        settings_fingerprint=fingerprint,
        baseline_algorithm_version=HOMEWORLD_BASELINE_ALGORITHM_VERSION,
        asserted_location_provenances=asserted_locations,
        asserted_sector_ownership=(
            existing.asserted_sector_ownership if existing is not None else ()
        ),
        asserted_planet_ownership=(
            existing.asserted_planet_ownership if existing is not None else ()
        ),
    )
    floor = _floor_aggregate_with_baseline_ownership(
        services,
        baseline_turn=baseline_turn,
        baseline_turn_info=baseline_turn_info,
        candidates=candidates,
    )
    record_baseline_report(
        build_baseline_report(
            game_id=services.game_id,
            perspective=services.perspective,
            baseline_turn=baseline_turn,
            recomputed=True,
            candidate_count=len(candidates),
            infer_ms=infer_ms,
            total_ms=(time.perf_counter() - total_t0) * 1000.0,
        )
    )
    return HomeworldBaselineEnsureResult(
        game_state=state,
        floor_aggregate=floor,
        recomputed=True,
    )


def ensure_homeworld_baseline(
    ctx: AnalyticQueryContext,
    *,
    shell_turn: TurnInfo | None = None,
    expected_generation: int | None = None,
) -> HomeworldBaselineEnsureResult:
    """Run baseline-only ensure: compute then persist game-global + floor.

    Does not copy-forward empty aggregates through the shell turn. Reads stored
    turns only (see :func:`resolve_baseline_turn`).

    ``expected_generation`` is the invalidation generation read before
    ``shell_turn`` was loaded. A save raises ``DiscardedWorkRefused`` once it
    moved. Saving a baseline can move it too, so a caller that goes on to save
    evidence names the result's ``evidence_generation`` instead.
    """
    result = compute_homeworld_baseline(ctx, shell_turn=shell_turn)
    services = resolve_homeworld_services(ctx)
    if result.recomputed:
        saved_generation = services.persistence.replace_baseline(
            services.game_id,
            services.perspective,
            result.game_state,
            result.floor_aggregate,
            expected_generation=expected_generation,
        )
        return replace(result, evidence_generation=saved_generation)
    result = replace(result, evidence_generation=expected_generation)
    rewritten = ensure_evidence_floor_algorithm_current(
        services,
        chain=services.evidence_chain(result.game_state.baseline_turn),
        expected_generation=expected_generation,
    )
    if not rewritten:
        return result
    floor = services.persistence.get_evidence_aggregate(
        services.game_id,
        services.perspective,
        result.game_state.baseline_turn,
    )
    if floor is None:
        raise ValidationError("homeworld floor evidence aggregate missing after fleet-age rewrite")
    return replace(result, floor_aggregate=floor)


def materialize_homeworld_candidates(
    services: HomeworldLocatorComputeServices,
    *,
    candidates: tuple[HomeworldCandidateRecord, ...],
    aggregate: HomeworldEvidenceAggregate,
    game_state: HomeworldLocatorGameState,
    shell_turn: TurnInfo,
    baseline_turn: int,
    baseline_degraded: bool,
    expected_generation: int | None = None,
) -> tuple[tuple[HomeworldCandidateRecord, ...], int | None]:
    """Ordered shell materialize: derive, unique-owner bind, cull, layout prior.

    Returns ``(candidates, sector_pin_planet_id)``. The pin is the planet that
    fixed homeworld sector rotation during partition (before ownership derive);
    callers must thread it onto the candidate view so overlays stay aligned.

    Design lock: docs/design-homeworld-locator-analytic.md §4.3.1 / §4.3.2.
    Asserted provenances merge above the evidence aggregate (ADR 0010).
    Single-SB and other machine strong facts affect confidence only via
    location provenances + derive -- not a parallel row-tier promote step.
    Unique-owner orphan bind runs after location derive so projection can use
    definite location pins (same uniqueness test as overlay ``is_pinned``),
    iterating to fixpoint so a bind-created pin can settle the next sector.
    Definite-keyed culls run after that bind so demoted machine pins near
    asserted definites are dropped; location-asserted planets stay protected.

    A new layout prior selection is written back onto ``aggregate``.
    ``expected_generation`` is the invalidation generation read before
    ``aggregate``: once it moved, the selection is returned but not saved, so an
    aggregate deleted meanwhile is not restored.
    """
    seeded = ensure_candidates_for_asserted_locations(
        inferred=candidates,
        asserted_location_provenances=game_state.asserted_location_provenances,
    )
    protected_planet_ids = frozenset(
        row.planet_id for row in game_state.asserted_location_provenances
    )
    merged = merge_homeworld_evidence_above_read(game_state=game_state, aggregate=aggregate)
    asserted_location_planet_ids = tuple(
        row.planet_id for row in game_state.asserted_location_provenances
    )
    partition = build_homeworld_sector_partition(
        shell_turn,
        candidates=seeded,
        baseline_turn=baseline_turn,
        shell_perspective=services.perspective,
        asserted_location_planet_ids=asserted_location_planet_ids,
    )
    sector_pin_planet_id = partition.pin.id if partition is not None else None
    adjusted = derive_candidates_from_merged_evidence(
        seeded,
        merged,
        race_id_by_owner_slot=race_id_by_owner_slot(shell_turn),
        planet_sector_index=(
            dict(partition.planet_sector_index) if partition is not None else None
        ),
    )
    adjusted = apply_unique_owner_orphan_bind(
        adjusted,
        replace(aggregate, sector_owner_sets=merged.sector_owner_sets),
        turn=shell_turn,
        shell_perspective=services.perspective,
        asserted_location_planet_ids=asserted_location_planet_ids,
    )
    adjusted = apply_definite_keyed_candidate_culls(
        adjusted,
        planets=shell_turn.planets,
        settings_turn=shell_turn,
        player_count=_player_count(shell_turn),
        protected_planet_ids=protected_planet_ids,
    )
    input_fingerprint = layout_prior_input_fingerprint(adjusted)
    evidence_lambda = get_config().homeworld_locator.origin_distance_evidence_lambda
    effective_observations = effective_origin_distance_observations(aggregate)
    evidence_fingerprint = layout_prior_evidence_fingerprint(effective_observations)
    if (
        aggregate.layout_prior_algorithm_version == LAYOUT_PRIOR_ALGORITHM_VERSION
        and aggregate.layout_prior_input_fingerprint == input_fingerprint
        and aggregate.layout_prior_evidence_lambda == evidence_lambda
        and aggregate.layout_prior_evidence_fingerprint == evidence_fingerprint
    ):
        selected = frozenset(aggregate.most_probable_planet_ids)
        return (
            tuple(replace(row, is_most_probable=row.planet_id in selected) for row in adjusted),
            sector_pin_planet_id,
        )

    interim_view = HomeworldCandidateView(
        candidates=adjusted,
        baseline_turn=baseline_turn,
        baseline_degraded=baseline_degraded,
        available=True,
        origin_distance_observations=effective_observations,
        sector_pin_planet_id=sector_pin_planet_id,
    )
    previous_most_probable = _previous_turn_most_probable_planet_ids(
        services,
        shell_turn=shell_turn,
    )
    annotated = apply_layout_prior_most_probable(
        adjusted,
        turn=shell_turn,
        view=interim_view,
        player_count=_player_count(shell_turn),
        origin_distance_observations=effective_observations,
        origin_distance_evidence_lambda=evidence_lambda,
        previous_most_probable_planet_ids=previous_most_probable,
        shell_perspective=services.perspective,
    )
    most_probable_ids = tuple(sorted(row.planet_id for row in annotated if row.is_most_probable))
    try:
        services.persistence.put_evidence_aggregate(
            services.game_id,
            services.perspective,
            replace(
                aggregate,
                layout_prior_algorithm_version=LAYOUT_PRIOR_ALGORITHM_VERSION,
                layout_prior_input_fingerprint=input_fingerprint,
                layout_prior_evidence_lambda=evidence_lambda,
                layout_prior_evidence_fingerprint=evidence_fingerprint,
                most_probable_planet_ids=most_probable_ids,
            ),
            expected_generation=expected_generation,
        )
    except DiscardedWorkRefused:
        logger.debug(
            "Layout prior selection of game %s perspective %s turn %s not saved: "
            "its aggregate was invalidated",
            services.game_id,
            services.perspective,
            aggregate.turn,
        )
    return annotated, sector_pin_planet_id


def _previous_turn_most_probable_planet_ids(
    services: HomeworldLocatorComputeServices,
    *,
    shell_turn: TurnInfo,
) -> tuple[int, ...]:
    """Prior shell-turn selection for continuity scoring, or empty when absent."""
    turn_number = int(shell_turn.settings.turn)
    if turn_number <= 1:
        return ()
    prior = services.persistence.get_evidence_aggregate(
        services.game_id,
        services.perspective,
        turn_number - 1,
    )
    if prior is None:
        return ()
    return prior.most_probable_planet_ids


def read_homeworld_candidate_view(
    ctx: AnalyticQueryContext,
    *,
    shell_turn: TurnInfo,
) -> HomeworldCandidateView:
    """Build the map/table candidate view from durable game-global + shell evidence.

    Does not call export ensure. REST ``compute_homeworld_locator`` uses this
    after orchestrator ensure; skip-service callers use
    ``materialize_homeworld_candidate_view``.
    """
    inactive = homeworld_locator_inactive_reason(shell_turn.settings)
    if inactive is not None:
        return empty_candidate_view(inactive_reason=inactive)

    services = resolve_homeworld_services(ctx)
    expected_generation = services.invalidation_generation()
    state = services.persistence.get_game_state(services.game_id)
    if state is None:
        raise ValidationError("homeworld locator game-global state missing after ensure")
    aggregate = evidence_aggregate_at_shell_turn(
        services,
        baseline_turn=state.baseline_turn,
        shell_turn=shell_turn.settings.turn,
    )
    if aggregate is None:
        raise ValidationError("homeworld locator shell evidence missing after ensure")

    candidates, sector_pin_planet_id = materialize_homeworld_candidates(
        services,
        candidates=state.candidates,
        aggregate=aggregate,
        game_state=state,
        shell_turn=shell_turn,
        baseline_turn=state.baseline_turn,
        baseline_degraded=state.baseline_degraded,
        expected_generation=expected_generation,
    )
    return HomeworldCandidateView(
        candidates=candidates,
        baseline_turn=state.baseline_turn,
        baseline_degraded=state.baseline_degraded,
        available=True,
        inactive_reason=None,
        origin_distance_observations=effective_origin_distance_observations(aggregate),
        sector_pin_planet_id=sector_pin_planet_id,
        fleet_age_observed_generation=aggregate.fleet_age_observed_generation,
    )


def materialize_homeworld_candidate_view(
    ctx: AnalyticQueryContext,
    *,
    shell_turn: TurnInfo,
) -> HomeworldCandidateView:
    """Ensure export/DAG evidence, then shape the map/table candidate view.

    Renders the stored shell aggregate even when the ensure root completed
    without satisfying the scope: a step built on a fleet-age-stale input
    stores a stale-by-construction aggregate, which a later ensure refines.
    """
    inactive = homeworld_locator_inactive_reason(shell_turn.settings)
    if inactive is not None:
        return empty_candidate_view(inactive_reason=inactive)

    services = resolve_homeworld_services(ctx)
    scope = ExportScope(
        game_id=services.game_id,
        perspective=services.perspective,
        turn=shell_turn.settings.turn,
    )
    from api.analytics.homeworld_locator.exports import ensure_homeworld_export

    ensure_homeworld_export(ctx, scope)
    return read_homeworld_candidate_view(ctx, shell_turn=shell_turn)
