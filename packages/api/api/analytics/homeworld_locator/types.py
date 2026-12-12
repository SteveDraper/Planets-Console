"""Persisted and serve-time types for the homeworld locator analytic."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from api.analytics.homeworld_locator.constants import ATTRIBUTION_INFERRED
from api.analytics.homeworld_locator.fleet_age_input import FleetAgeInputStamp
from api.analytics.homeworld_locator.fleet_age_refetch import FLEET_AGE_RETAINED_CHANGES
from api.analytics.homeworld_locator.models import (
    CONFIDENCE_POSSIBLE,
    HomeworldSingleStarbasePromotion,
    InferredHomeworldCandidate,
    LocationProvenance,
    OriginDistanceObservation,
    SectorOwnerMember,
)


@dataclass(frozen=True)
class HomeworldCandidateRecord:
    """One homeworld candidate (materialized view; not the durable assertion store)."""

    planet_id: int
    perspective: int | None
    confidence_tier: str
    attribution: str = ATTRIBUTION_INFERRED
    """Legacy field retained on the dataclass; durable authority is provenance lists.

    Persist and derive keep this as ``inferred``. Wire emit may map
    ``asserted_cue`` → ``user_asserted`` for FE compat (ADR 0010).
    """

    is_most_probable: bool = False
    asserted_cue: bool = False
    """Derived: asserted-strength provenance present on location and/or ownership."""
    location_asserted: bool = False
    """Derived: asserted-strength provenance present on the location axis only."""


@dataclass(frozen=True)
class HomeworldLocatorGameState:
    """Game-global homeworld locator state (candidates + baseline + asserts)."""

    candidates: tuple[HomeworldCandidateRecord, ...]
    baseline_turn: int
    baseline_degraded: bool
    settings_fingerprint: tuple[object, ...] = ()
    baseline_algorithm_version: int = 0
    """``HOMEWORLD_BASELINE_ALGORITHM_VERSION`` at last baseline write; 0 = pre-version."""
    asserted_location_provenances: tuple[LocationProvenance, ...] = ()
    """Durable UI location asserts (positive only); merged above evidence read."""
    asserted_sector_ownership: tuple[tuple[int, tuple[SectorOwnerMember, ...]], ...] = ()
    """Durable UI ownership asserts keyed by sector index when sectors exist."""
    asserted_planet_ownership: tuple[tuple[int, tuple[SectorOwnerMember, ...]], ...] = ()
    """Durable UI ownership asserts keyed by planet id when sectors do not exist."""


@dataclass(frozen=True)
class FleetAgeChangeClock:
    """Perspective fleet-age change clock: when each turn's build-turn identity last changed.

    ``generation`` counts build-turn identity changes and only grows.
    ``last_change_by_turn`` holds sorted ``(turn, generation)`` pairs, one per
    turn, naming the generation of that turn's latest change. ``changes`` is the
    retained suffix of ``(generation, turn)`` pairs, oldest first, that the
    refetch notice reads.

    An evidence aggregate stores the generation its refine read before it read
    ledger stamps (``fleet_age_observed_generation``); it is stale when a turn
    it reads changed after that generation.
    """

    generation: int
    last_change_by_turn: tuple[tuple[int, int], ...]
    changes: tuple[tuple[int, int], ...]

    @classmethod
    def empty(cls) -> FleetAgeChangeClock:
        """The clock before any identity change (also a missing document)."""
        return cls(generation=0, last_change_by_turn=(), changes=())

    def last_change(self, turn: int) -> int | None:
        """Generation of the latest identity change at ``turn``, or None when it never changed."""
        for changed_turn, generation in self.last_change_by_turn:
            if changed_turn == turn:
                return generation
        return None

    def with_identity_change(self, turn: int) -> FleetAgeChangeClock:
        """Record one build-turn identity change at ``turn`` under the next generation."""
        generation = self.generation + 1
        by_turn = dict(self.last_change_by_turn)
        by_turn[turn] = generation
        return FleetAgeChangeClock(
            generation=generation,
            last_change_by_turn=tuple(sorted(by_turn.items())),
            changes=(self.changes + ((generation, turn),))[-FLEET_AGE_RETAINED_CHANGES:],
        )

    def is_stale(self, observed_generation: int, turns_read: Iterable[int]) -> bool:
        """True when an aggregate that observed ``observed_generation`` is fleet-age stale.

        Stale when any turn in ``turns_read`` changed after that generation, or
        when the observed generation is ahead of this clock (the clock was reset
        while aggregates were kept).
        """
        if observed_generation > self.generation:
            return True
        read = set(turns_read)
        return any(
            turn in read and generation > observed_generation
            for turn, generation in self.last_change_by_turn
        )


@dataclass(frozen=True)
class HomeworldEvidenceAggregate:
    """Turn-scoped durable evidence aggregate refined through the shell turn."""

    turn: int
    baseline_turn: int
    """Turn that supplied the homeworld inference baseline for this chain."""
    fleet_age_observed_generation: int
    """Fleet-age change clock generation this aggregate's refine observed (see
    ``FleetAgeChangeClock.is_stale``). 0 when no change had been recorded."""

    origin_distance_observations: tuple[OriginDistanceObservation, ...] = ()
    single_starbase_promotions: tuple[HomeworldSingleStarbasePromotion, ...] = ()
    # Sticky soft OD freeze: last turn whose observations participate in layout-prior
    # cost. Set on first shell at/over shared ship limit to T_limit-1, where T_limit
    # is the earliest scoreboard-history turn at/over the limit.
    origin_distance_evidence_through_turn: int | None = None
    # Ownership evidence (#269): per-sector possible-owner sets + sticky per-owner
    # remaining possible-sector sets (None-equivalent omitted = uninitialized).
    sector_owner_sets: tuple[tuple[int, tuple[SectorOwnerMember, ...]], ...] = ()
    """``(sector_index, members)`` rows; empty when no ownership attributions yet."""
    owner_possible_sectors: tuple[tuple[int, tuple[int, ...]], ...] = ()
    """``(owner_slot, remaining_sector_indexes)`` after envelope intersections."""
    location_provenances: tuple[LocationProvenance, ...] = ()
    """Machine location provenances accumulated through this turn (not UI asserts)."""
    evidence_algorithm_version: int = 0
    """``HOMEWORLD_EVIDENCE_ALGORITHM_VERSION`` at last refine write; 0 = pre-version."""
    fleet_age_input_stamp: FleetAgeInputStamp | None = None
    """Build-turn maps read from roster ledger files at this turn.

    ``None`` means this aggregate was written before stamps existed.
    A player entry with ``missing`` is a file that was not on disk.
    """
    # Shell-turn layout-prior selection only; absent until first candidate-view materialize.
    layout_prior_algorithm_version: int | None = None
    layout_prior_input_fingerprint: tuple[tuple[int, str, int | None], ...] = ()
    """Post-derive/cull candidate triples that fed selection (planet, tier, perspective)."""
    layout_prior_evidence_lambda: float | None = None
    """Configured soft-evidence λ used for the stored selection; part of the reuse key."""
    layout_prior_evidence_fingerprint: str | None = None
    """SHA-256 hex of effective soft OD observations; part of the reuse key."""
    most_probable_planet_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class HomeworldCandidateView:
    """Shell candidate view for map/table (selection may be reused from shell aggregate)."""

    candidates: tuple[HomeworldCandidateRecord, ...]
    baseline_turn: int
    baseline_degraded: bool
    available: bool
    inactive_reason: str | None = None
    # Soft layout-prior evidence from the shell evidence aggregate (may be empty).
    origin_distance_observations: tuple[OriginDistanceObservation, ...] = ()
    # Pin used for sector partition during materialize (pre-derive). Overlay and
    # layout-prior geometry must reuse this so ownership binds cannot rotate the ring.
    sector_pin_planet_id: int | None = None


@dataclass(frozen=True)
class HomeworldBaselineEnsureResult:
    """Outcome of baseline-only ensure (game-global + floor aggregate)."""

    game_state: HomeworldLocatorGameState
    floor_aggregate: HomeworldEvidenceAggregate
    recomputed: bool


def candidate_records_from_inferred(
    inferred: tuple[InferredHomeworldCandidate, ...],
) -> tuple[HomeworldCandidateRecord, ...]:
    return tuple(
        HomeworldCandidateRecord(
            planet_id=row.planet_id,
            perspective=row.perspective,
            confidence_tier=row.confidence_tier,
            attribution=row.attribution,
            location_asserted=row.location_asserted,
        )
        for row in inferred
    )


def ensure_candidates_for_asserted_locations(
    *,
    inferred: Sequence[HomeworldCandidateRecord],
    asserted_location_provenances: Sequence[LocationProvenance],
) -> tuple[HomeworldCandidateRecord, ...]:
    """Keep inferred rows; add possible shells for asserted location planets missing from set."""
    by_planet = {row.planet_id: row for row in inferred}
    for provenance in asserted_location_provenances:
        if provenance.planet_id in by_planet:
            continue
        by_planet[provenance.planet_id] = HomeworldCandidateRecord(
            planet_id=provenance.planet_id,
            perspective=None,
            confidence_tier=CONFIDENCE_POSSIBLE,
        )
    return tuple(sorted(by_planet.values(), key=lambda row: row.planet_id))


def empty_candidate_view(*, inactive_reason: str | None = None) -> HomeworldCandidateView:
    return HomeworldCandidateView(
        candidates=(),
        baseline_turn=0,
        baseline_degraded=False,
        available=inactive_reason is None,
        inactive_reason=inactive_reason,
    )


__all__ = [
    "FleetAgeChangeClock",
    "FleetAgeInputStamp",
    "HomeworldBaselineEnsureResult",
    "HomeworldCandidateRecord",
    "HomeworldCandidateView",
    "HomeworldEvidenceAggregate",
    "HomeworldLocatorGameState",
    "candidate_records_from_inferred",
    "empty_candidate_view",
    "ensure_candidates_for_asserted_locations",
]
