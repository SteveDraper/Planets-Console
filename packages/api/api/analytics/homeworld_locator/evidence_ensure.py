"""Ensure homeworld evidence aggregates via single-step refine.

Multi-turn gap-fill is owned by export/orchestrator DAG unwind
(``ENSURE_DEPENDENCIES`` self-chain). This module advances at most one turn.
Satisfaction is the shell aggregate judged against the durable fleet-age change
clock along its evidence chain. Ledger stamps are read only when a turn is
refined. A fleet-age-stale input never fails a step: the result inherits the
staleness and is refined again by a later ensure.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, replace

from api.analytics.homeworld_locator.compute_services import HomeworldLocatorComputeServices
from api.analytics.homeworld_locator.constants import HOMEWORLD_EVIDENCE_ALGORITHM_VERSION
from api.analytics.homeworld_locator.evidence_chain import HomeworldEvidenceChain
from api.analytics.homeworld_locator.evidence_refine import (
    EvidenceRefineComputeResult,
    candidate_planet_ids_from_records,
    refine_homeworld_evidence_aggregate,
)
from api.analytics.homeworld_locator.evidence_refine_report import (
    EvidenceRefineOuterTimingMs,
    build_evidence_refine_report,
)
from api.analytics.homeworld_locator.evidence_refine_timing_history import (
    record_evidence_refine_report,
)
from api.analytics.homeworld_locator.fleet_age_observation import (
    EvidencePrior,
    is_fleet_age_stale,
    read_fleet_age_observation,
    stored_observed_generation,
)
from api.analytics.homeworld_locator.location_evidence import (
    baseline_profile_location_provenances,
    definite_candidate_planet_ids,
)
from api.analytics.homeworld_locator.types import (
    FleetAgeChangeClock,
    HomeworldEvidenceAggregate,
    HomeworldLocatorGameState,
)
from api.errors import ValidationError
from api.models.game import TurnInfo


def _game_state_rooting_chain(
    services: HomeworldLocatorComputeServices,
    *,
    chain: HomeworldEvidenceChain,
    purpose: str,
) -> HomeworldLocatorGameState:
    """The game-global state, which must exist and be the baseline ``chain`` is rooted at.

    Raises ``ValidationError`` naming ``purpose`` otherwise.
    """
    state = services.persistence.get_game_state(services.game_id)
    if state is None:
        raise ValidationError(f"homeworld game-global state missing before {purpose}")
    if state.baseline_turn != chain.baseline_turn:
        raise ValidationError(
            f"homeworld {purpose} chain baseline_turn does not match game-global state"
        )
    return state


def evidence_aggregate_at_shell_turn(
    services: HomeworldLocatorComputeServices,
    *,
    baseline_turn: int,
    shell_turn: int,
) -> HomeworldEvidenceAggregate | None:
    target_turn = shell_turn if shell_turn > baseline_turn else baseline_turn
    return services.persistence.get_evidence_aggregate(
        services.game_id,
        services.perspective,
        target_turn,
    )


def evidence_aggregate_is_current(
    aggregate: HomeworldEvidenceAggregate,
    *,
    chain: HomeworldEvidenceChain,
    clock: FleetAgeChangeClock,
) -> bool:
    """True when ``aggregate`` matches the baseline and is not fleet-age stale.

    The change clock is the only fleet-age authority. This does not read ledger
    files.
    """
    if aggregate.baseline_turn != chain.baseline_turn:
        return False
    if aggregate.evidence_algorithm_version != HOMEWORLD_EVIDENCE_ALGORITHM_VERSION:
        return False
    return not is_fleet_age_stale(aggregate, clock=clock, chain=chain)


def current_shell_evidence_aggregate(
    services: HomeworldLocatorComputeServices,
    *,
    chain: HomeworldEvidenceChain,
    shell_turn: int,
) -> HomeworldEvidenceAggregate | None:
    """The aggregate shown at ``shell_turn`` when it is current for ``chain``, else None.

    Reads the aggregate, then the change clock, so an aggregate written after
    the clock read is never judged against an older clock. This does not read
    ledger files and does not walk earlier turns. The stored aggregate stays in
    place when this returns None.
    """
    cursor = max(shell_turn, chain.baseline_turn)
    aggregate = services.persistence.get_evidence_aggregate(
        services.game_id,
        services.perspective,
        cursor,
    )
    if aggregate is None or aggregate.turn != cursor:
        return None
    clock = services.persistence.get_fleet_age_change_clock(
        services.game_id,
        services.perspective,
    )
    if not evidence_aggregate_is_current(aggregate, chain=chain, clock=clock):
        return None
    return aggregate


def _floor_prior_for_algorithm_rewrite(
    floor: HomeworldEvidenceAggregate,
    *,
    definite_planet_ids: Sequence[int],
) -> HomeworldEvidenceAggregate:
    """Clear sticky ownership and remint baseline-profile location provenances.

    OD / single-SB upserts are idempotent on re-refine; ownership intersections are
    not -- intersecting a loosened envelope into a prior narrowed set cannot restore
    wrongly excluded sectors.

    Legacy floors may lack ``baseline_profile`` rows; remint from game-global
    definites so a later weak OD mint cannot demote baseline pins at derive time.
    """
    return replace(
        floor,
        sector_owner_sets=(),
        owner_possible_sectors=(),
        location_provenances=baseline_profile_location_provenances(
            baseline_turn=floor.baseline_turn,
            definite_planet_ids=definite_planet_ids,
        ),
    )


def ensure_evidence_floor_algorithm_current(
    services: HomeworldLocatorComputeServices,
    *,
    chain: HomeworldEvidenceChain,
    expected_generation: int | None = None,
) -> bool:
    """Rewrite+persist the baseline floor when its algorithm version or fleet-age input is stale.

    Sole owner of floor algorithm rewrites (export DAG skips ensuring turn 1 as
    a refine node; new floors accumulate ownership inside baseline write).
    Clears sticky ownership before re-accumulate, then stamps the current
    version, the on-disk fleet-age input and the clock generation read before
    it. A current floor does not read ledger files. Returns True when a rewrite
    was persisted. Does not delete later-turn aggregates.

    ``expected_generation`` is the invalidation generation read before this
    work's inputs; the rewrite raises ``DiscardedWorkRefused`` once it moved.
    """
    baseline_turn = chain.baseline_turn
    state = _game_state_rooting_chain(services, chain=chain, purpose="evidence floor rewrite")

    floor = services.persistence.get_evidence_aggregate(
        services.game_id,
        services.perspective,
        baseline_turn,
    )
    if floor is None:
        raise ValidationError("homeworld floor evidence aggregate missing before algorithm rewrite")

    clock = services.persistence.get_fleet_age_change_clock(
        services.game_id,
        services.perspective,
    )
    if evidence_aggregate_is_current(floor, chain=chain, clock=clock):
        return False

    turn = services.load_turn(baseline_turn)
    if turn is None:
        raise ValidationError(
            f"homeworld baseline turn {baseline_turn} is not stored; "
            "required to rewrite stale evidenceAlgorithmVersion or fleet-age input stamp"
        )
    observation = read_fleet_age_observation(services, turn=turn)

    candidate_ids = candidate_planet_ids_from_records(state.candidates)
    planets_by_id = {planet.id: planet for planet in turn.planets}
    computed = refine_homeworld_evidence_aggregate(
        _floor_prior_for_algorithm_rewrite(
            floor,
            definite_planet_ids=definite_candidate_planet_ids(state.candidates),
        ),
        turn=turn,
        candidates=state.candidates,
        candidate_planet_ids_set=candidate_ids,
        planets_by_id=planets_by_id,
        load_turn=services.load_turn,
        fleet_age_input_stamp=observation.stamp,
        fleet_age_observed_generation=stored_observed_generation(observation, None),
    )
    services.persistence.put_evidence_aggregate(
        services.game_id,
        services.perspective,
        computed.aggregate,
        expected_generation=expected_generation,
    )
    return True


@dataclass(frozen=True)
class EvidenceRefineStepResult:
    """Outcome of :func:`refine_homeworld_evidence_step`."""

    aggregate: HomeworldEvidenceAggregate
    """True when refine work ran (report should be recorded after optional persist)."""
    computed: bool
    compute: EvidenceRefineComputeResult | None = None
    load_game_state_ms: float = 0.0
    load_prior_ms: float = 0.0
    step_elapsed_ms: float = 0.0
    """Wall time of the whole step: satisfaction probe, floor rewrite and compute."""


def refine_homeworld_evidence_step(
    services: HomeworldLocatorComputeServices,
    *,
    turn: TurnInfo,
    chain: HomeworldEvidenceChain,
    expected_generation: int | None = None,
) -> EvidenceRefineStepResult:
    """Refine evidence at ``turn`` by one step without persisting its result.

    Probes the shell aggregate once: a current one is returned uncomputed.
    Otherwise brings the floor current, then runs
    :func:`compute_homeworld_evidence_refine_step`. ``chain`` must be rooted
    at the game-global baseline on either path; the game-global state is read
    after the probe so a satisfied return is checked against it too. Assumes
    the prior aggregate is already durable via DAG unwind /
    ``ENSURE_DEPENDENCIES``. ``expected_generation`` guards the floor rewrite, the
    one write this step makes.
    """
    step_t0 = time.perf_counter()
    current = current_shell_evidence_aggregate(
        services,
        chain=chain,
        shell_turn=turn.settings.turn,
    )
    if current is not None:
        _game_state_rooting_chain(services, chain=chain, purpose="evidence refine")
        step = EvidenceRefineStepResult(aggregate=current, computed=False)
    else:
        ensure_evidence_floor_algorithm_current(
            services, chain=chain, expected_generation=expected_generation
        )
        step = compute_homeworld_evidence_refine_step(services, turn=turn, chain=chain)
    return replace(step, step_elapsed_ms=(time.perf_counter() - step_t0) * 1000.0)


def compute_homeworld_evidence_refine_step(
    services: HomeworldLocatorComputeServices,
    *,
    turn: TurnInfo,
    chain: HomeworldEvidenceChain,
) -> EvidenceRefineStepResult:
    """Compute one refine step for ``turn`` with timing payload, without persisting.

    Does not probe satisfaction; :func:`refine_homeworld_evidence_step` does
    that first. Floor algorithm bumps are owned exclusively by
    :func:`ensure_evidence_floor_algorithm_current`, which must run first. A
    turn at or below the baseline returns the floor uncomputed: a floor with a
    stale algorithm version fails closed, a fleet-age-stale floor is returned as
    it is. When the ensure floor skips intermediate turns (accelerated start),
    the prior is the baseline floor. A fleet-age-stale prior is refined anyway
    and the result stores the prior's observed generation, so it stays stale
    until both are refined again. ``chain`` must be rooted at the game-global
    baseline. ``step_elapsed_ms`` is left to the ladder that times the whole step.
    """
    state_t0 = time.perf_counter()
    state = _game_state_rooting_chain(services, chain=chain, purpose="evidence refine")
    load_game_state_ms = (time.perf_counter() - state_t0) * 1000.0

    shell = turn.settings.turn
    baseline_turn = chain.baseline_turn

    prior_turn = chain.prior(shell)
    if prior_turn is None:
        floor = services.persistence.get_evidence_aggregate(
            services.game_id,
            services.perspective,
            baseline_turn,
        )
        if floor is None:
            raise ValidationError("homeworld floor evidence aggregate missing before refine")
        if floor.evidence_algorithm_version != HOMEWORLD_EVIDENCE_ALGORITHM_VERSION:
            raise ValidationError(
                f"homeworld floor evidence aggregate has stale "
                f"evidenceAlgorithmVersion {floor.evidence_algorithm_version}; "
                f"expected {HOMEWORLD_EVIDENCE_ALGORITHM_VERSION} "
                "(call ensure_evidence_floor_algorithm_current first)"
            )
        # A floor gone fleet-age stale since its rewrite is shown as it is; the
        # next ensure rewrites it.
        return EvidenceRefineStepResult(aggregate=floor, computed=False)

    prior_t0 = time.perf_counter()
    prior = services.persistence.get_evidence_aggregate(
        services.game_id,
        services.perspective,
        prior_turn,
    )
    load_prior_ms = (time.perf_counter() - prior_t0) * 1000.0
    if prior is None or prior.baseline_turn != baseline_turn:
        raise ValidationError(
            f"homeworld evidence aggregate before turn {shell} is required before refine"
        )
    if prior.evidence_algorithm_version != HOMEWORLD_EVIDENCE_ALGORITHM_VERSION:
        raise ValidationError(
            f"homeworld evidence aggregate before turn {shell} has stale "
            f"evidenceAlgorithmVersion {prior.evidence_algorithm_version}; "
            f"expected {HOMEWORLD_EVIDENCE_ALGORITHM_VERSION}"
        )
    # Read after the prior, so the prior's observed generation is at most this
    # clock's unless the clock was reset.
    observation = read_fleet_age_observation(services, turn=turn)

    candidate_ids = candidate_planet_ids_from_records(state.candidates)
    planets_by_id = {planet.id: planet for planet in turn.planets}

    computed = refine_homeworld_evidence_aggregate(
        prior,
        turn=turn,
        candidates=state.candidates,
        candidate_planet_ids_set=candidate_ids,
        planets_by_id=planets_by_id,
        load_turn=services.load_turn,
        fleet_age_input_stamp=observation.stamp,
        fleet_age_observed_generation=stored_observed_generation(
            observation,
            EvidencePrior(aggregate=prior, chain=chain),
        ),
    )
    return EvidenceRefineStepResult(
        aggregate=computed.aggregate,
        computed=True,
        compute=computed,
        load_game_state_ms=load_game_state_ms,
        load_prior_ms=load_prior_ms,
    )


def record_evidence_refine_step_report(
    services: HomeworldLocatorComputeServices,
    *,
    turn: TurnInfo,
    step: EvidenceRefineStepResult,
    persist_ms: float = 0.0,
) -> None:
    """Record timing for a computed refine step (no-op when ``step.computed`` is false)."""
    if not step.computed or step.compute is None:
        return
    record_evidence_refine_report(
        build_evidence_refine_report(
            game_id=services.game_id,
            turn=turn.settings.turn,
            perspective=services.perspective,
            baseline_turn=step.aggregate.baseline_turn,
            timing_inner=step.compute.timing,
            timing_outer=EvidenceRefineOuterTimingMs(
                load_game_state_ms=step.load_game_state_ms,
                load_prior_ms=step.load_prior_ms,
                refine_inner_ms=step.compute.timing.total_ms,
                persist_ms=persist_ms,
                total_ms=step.step_elapsed_ms + persist_ms,
            ),
            counts=step.compute.counts,
        )
    )


def ensure_homeworld_evidence_refined(
    services: HomeworldLocatorComputeServices,
    *,
    shell_turn: TurnInfo,
    chain: HomeworldEvidenceChain,
    expected_generation: int | None = None,
) -> HomeworldEvidenceAggregate:
    """Ensure evidence at the shell turn via a single refine step, then persist.

    Prior-turn gap-fill must already have run via ``ENSURE_DEPENDENCIES`` unwind.
    ``chain`` must be rooted at the durable game-global baseline;
    :func:`refine_homeworld_evidence_step` raises ``ValidationError`` otherwise.
    When this turn is refined, ship ages are read from each roster player's
    on-disk ledger, including an approximate or generation-behind file. A
    missing file contributes no ages. A satisfied turn does not read ledgers.

    ``expected_generation`` is the invalidation generation read before
    ``shell_turn`` was loaded. A save raises ``DiscardedWorkRefused`` once it moved.
    """
    step = refine_homeworld_evidence_step(
        services,
        turn=shell_turn,
        chain=chain,
        expected_generation=expected_generation,
    )
    persist_ms = 0.0
    if step.computed:
        persist_t0 = time.perf_counter()
        services.persistence.put_evidence_aggregate(
            services.game_id,
            services.perspective,
            step.aggregate,
            expected_generation=expected_generation,
        )
        persist_ms = (time.perf_counter() - persist_t0) * 1000.0
    record_evidence_refine_step_report(services, turn=shell_turn, step=step, persist_ms=persist_ms)
    return step.aggregate
