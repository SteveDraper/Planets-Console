"""Read, write, and invalidate homeworld locator persistence documents."""

from __future__ import annotations

import threading

from api.analytics.fleet.ledger_persisted_event import FleetAgeIdentityChanged
from api.analytics.homeworld_locator.constants import ANALYTIC_ID
from api.analytics.homeworld_locator.serialization import (
    fleet_age_change_clock_from_json,
    fleet_age_change_clock_to_json,
    homeworld_evidence_aggregate_from_json,
    homeworld_evidence_aggregate_to_json,
    homeworld_locator_game_state_from_json,
    homeworld_locator_game_state_to_json,
)
from api.analytics.homeworld_locator.types import (
    FleetAgeChangeClock,
    HomeworldEvidenceAggregate,
    HomeworldLocatorGameState,
    ensure_candidates_for_asserted_locations,
)
from api.analytics.persistence_paths import (
    game_global_analytic_document_key,
    perspective_analytic_document_key,
    perspective_turns_prefix,
    turn_scoped_analytic_document_key,
)
from api.errors import DiscardedWorkRefused, NotFoundError, ValidationError
from api.evidence_losses import EvidenceLosses
from api.storage.base import StorageBackend
from api.storage.operations import delete_if_present, list_int_segments


class HomeworldLocatorPersistenceService:
    """Persist game-global candidates, evidence aggregates, and the fleet-age change clock.

    Logical paths (ADR 0002):
    - Game-global: ``games/{gameId}/analytics/homeworld-locator``
    - Evidence: ``games/{gameId}/{perspective}/turns/{turn}/analytics/homeworld-locator``
    - Fleet-age change clock: ``games/{gameId}/{perspective}/analytics/homeworld-locator``

    The clock is written only when a roster ledger's build-turn map is created,
    removed, or edited (``FleetAgeChangeClock.with_identity_change``). Refines
    read it without the lock and never write it; each aggregate carries the
    generation its refine observed.

    **Invalidation generation:** each ``(game_id, perspective)`` has an in-memory
    counter. ``invalidate_evidence_from_turn`` deletes and bumps it in one
    generation-lock hold, whether or not an aggregate was stored. An evidence
    write that names the generation it was computed under is compared and written
    in one hold too, so no aggregate built before an invalidation lands after it.

    ``evidence_losses`` counts, per ``(game_id,)``, the writes and deletes of the
    game-global state, and per ``(game_id, perspective)`` the evidence aggregates
    deleted.
    """

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage
        self._invalidation_generation: dict[tuple[int, int], int] = {}
        # Re-entrant so a baseline replacement can hold it across the invalidation
        # and the writes. Holders do storage I/O only, so it stays a leaf lock.
        self._generation_lock = threading.RLock()
        self._change_clock_lock = threading.Lock()
        self.evidence_losses = EvidenceLosses()

    @staticmethod
    def game_global_document_key(game_id: int) -> str:
        return game_global_analytic_document_key(game_id, ANALYTIC_ID)

    @staticmethod
    def evidence_document_key(game_id: int, perspective: int, turn_number: int) -> str:
        return turn_scoped_analytic_document_key(game_id, perspective, turn_number, ANALYTIC_ID)

    @staticmethod
    def fleet_age_change_clock_key(game_id: int, perspective: int) -> str:
        return perspective_analytic_document_key(game_id, perspective, ANALYTIC_ID)

    def get_game_state(self, game_id: int) -> HomeworldLocatorGameState | None:
        try:
            data = self._storage.get(self.game_global_document_key(game_id))
        except NotFoundError:
            return None
        if data is None:
            return None
        if not isinstance(data, dict):
            raise ValidationError("homeworld locator game-global document must be a JSON object")
        return homeworld_locator_game_state_from_json(data)

    def put_game_state(self, game_id: int, state: HomeworldLocatorGameState) -> None:
        """Store the game-global state. Any write may replace the baseline, so it is a loss."""
        self._storage.put(
            self.game_global_document_key(game_id),
            homeworld_locator_game_state_to_json(state),
        )
        self.evidence_losses.record((game_id,))

    def get_evidence_aggregate(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> HomeworldEvidenceAggregate | None:
        try:
            data = self._storage.get(self.evidence_document_key(game_id, perspective, turn_number))
        except NotFoundError:
            return None
        if data is None:
            return None
        if not isinstance(data, dict):
            raise ValidationError("homeworld evidence aggregate document must be a JSON object")
        return homeworld_evidence_aggregate_from_json(data)

    def put_evidence_aggregate(
        self,
        game_id: int,
        perspective: int,
        aggregate: HomeworldEvidenceAggregate,
        *,
        expected_generation: int | None = None,
    ) -> None:
        """Store one evidence aggregate.

        ``expected_generation`` is the invalidation generation read before the
        inputs of ``aggregate``. The compare and the write happen in one
        generation-lock hold; a mismatch raises ``DiscardedWorkRefused`` and
        writes nothing. Only a caller with no in-flight inputs omits it.
        """
        with self._generation_lock:
            self._refuse_moved_generation(game_id, perspective, expected_generation)
            self._storage.put(
                self.evidence_document_key(game_id, perspective, aggregate.turn),
                homeworld_evidence_aggregate_to_json(aggregate),
            )

    def has_baseline_floor(
        self,
        game_id: int,
        perspective: int,
    ) -> bool:
        """True when game-global state and its floor evidence aggregate both exist."""
        state = self.get_game_state(game_id)
        if state is None:
            return False
        floor = self.get_evidence_aggregate(game_id, perspective, state.baseline_turn)
        return floor is not None and floor.baseline_turn == state.baseline_turn

    def put_baseline(
        self,
        game_id: int,
        perspective: int,
        state: HomeworldLocatorGameState,
        floor_aggregate: HomeworldEvidenceAggregate,
    ) -> None:
        if floor_aggregate.turn != state.baseline_turn:
            raise ValidationError(
                "homeworld floor aggregate turn must match game-global baseline_turn"
            )
        if floor_aggregate.baseline_turn != state.baseline_turn:
            raise ValidationError(
                "homeworld floor aggregate baseline_turn must match game-global baseline_turn"
            )
        self.put_game_state(game_id, state)
        self.put_evidence_aggregate(game_id, perspective, floor_aggregate)

    def replace_baseline(
        self,
        game_id: int,
        perspective: int,
        state: HomeworldLocatorGameState,
        floor_aggregate: HomeworldEvidenceAggregate,
        *,
        expected_generation: int | None = None,
    ) -> int:
        """Store a recomputed baseline in place of the evidence chain it supersedes.

        One generation-lock hold compares ``expected_generation`` (as
        :meth:`put_evidence_aggregate` does), deletes the evidence from the baseline
        turn and stores the baseline. The generation is bumped only when an
        aggregate was deleted: work built on the old baseline has read one, and a
        first baseline has no such work to discard. Returns the generation after
        the save, which later work of the same caller names.
        """
        with self._generation_lock:
            self._refuse_moved_generation(game_id, perspective, expected_generation)
            if self._delete_evidence_from_turn(game_id, perspective, state.baseline_turn):
                self.bump_invalidation_generation(game_id, perspective)
            self.put_baseline(game_id, perspective, state, floor_aggregate)
            return self.invalidation_generation(game_id, perspective)

    def get_fleet_age_change_clock(
        self,
        game_id: int,
        perspective: int,
    ) -> FleetAgeChangeClock:
        """The perspective's change clock; empty when no change was ever recorded."""
        try:
            data = self._storage.get(self.fleet_age_change_clock_key(game_id, perspective))
        except NotFoundError:
            return FleetAgeChangeClock.empty()
        if data is None:
            return FleetAgeChangeClock.empty()
        return fleet_age_change_clock_from_json(data)

    def record_fleet_age_identity_changed(self, event: FleetAgeIdentityChanged) -> None:
        """Record one build-turn identity change at ``event.turn`` on the change clock."""
        if event.turn < 1:
            raise ValidationError("fleet-age identity change turn must be >= 1")
        with self._change_clock_lock:
            clock = self.get_fleet_age_change_clock(event.game_id, event.perspective)
            self._storage.put(
                self.fleet_age_change_clock_key(event.game_id, event.perspective),
                fleet_age_change_clock_to_json(clock.with_identity_change(event.turn)),
            )

    def invalidate_inferred_game_state(self, game_id: int) -> HomeworldLocatorGameState | None:
        """Drop inferred game-global candidates; preserve asserted provenances when present."""
        existing = self.get_game_state(game_id)
        if existing is None:
            return None
        has_asserts = bool(
            existing.asserted_location_provenances
            or existing.asserted_sector_ownership
            or existing.asserted_planet_ownership
        )
        if not has_asserts:
            if delete_if_present(self._storage, self.game_global_document_key(game_id)):
                self.evidence_losses.record((game_id,))
            self._bump_generations_for_game(game_id)
            return None
        retained_candidates = ensure_candidates_for_asserted_locations(
            inferred=(),
            asserted_location_provenances=existing.asserted_location_provenances,
        )
        retained = HomeworldLocatorGameState(
            candidates=retained_candidates,
            baseline_turn=existing.baseline_turn,
            baseline_degraded=existing.baseline_degraded,
            settings_fingerprint=(),
            baseline_algorithm_version=existing.baseline_algorithm_version,
            asserted_location_provenances=existing.asserted_location_provenances,
            asserted_sector_ownership=existing.asserted_sector_ownership,
            asserted_planet_ownership=existing.asserted_planet_ownership,
        )
        self.put_game_state(game_id, retained)
        self._bump_generations_for_game(game_id)
        return retained

    def invalidate_evidence_from_turn(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> list[int]:
        """Delete evidence aggregates at turns ``>= turn_number`` and bump the generation.

        Both happen in one generation-lock hold. The bump does not depend on a
        file being deleted: a step in flight may have read the replaced inputs
        before it stored anything. It comes first, so a delete that fails partway
        has still discarded that step.
        """
        if turn_number < 1:
            raise ValidationError("turn_number must be >= 1")
        with self._generation_lock:
            self.bump_invalidation_generation(game_id, perspective)
            return self._delete_evidence_from_turn(game_id, perspective, turn_number)

    def clear_baseline_for_recompute(self, game_id: int, perspective: int) -> None:
        """Clear inferred game-global state and all evidence aggregates for one perspective."""
        self.invalidate_inferred_game_state(game_id)
        self.invalidate_evidence_from_turn(game_id, perspective, 1)

    def bump_invalidation_generation(self, game_id: int, perspective: int) -> int:
        with self._generation_lock:
            key = (game_id, perspective)
            next_gen = self._invalidation_generation.get(key, 0) + 1
            self._invalidation_generation[key] = next_gen
            return next_gen

    def invalidation_generation(self, game_id: int, perspective: int) -> int:
        with self._generation_lock:
            return self._invalidation_generation.get((game_id, perspective), 0)

    def _delete_evidence_from_turn(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> list[int]:
        """Delete aggregates at turns ``>= turn_number``; return them. Caller holds the lock."""
        cleared: list[int] = []
        for stored_turn in self._stored_turn_numbers(game_id, perspective):
            if stored_turn < turn_number:
                continue
            if delete_if_present(
                self._storage, self.evidence_document_key(game_id, perspective, stored_turn)
            ):
                self.evidence_losses.record((game_id, perspective))
                cleared.append(stored_turn)
        return cleared

    def _refuse_moved_generation(
        self,
        game_id: int,
        perspective: int,
        expected_generation: int | None,
    ) -> None:
        """Raise when the generation is no longer the expected one. Caller holds the lock."""
        if expected_generation is None:
            return
        if self.invalidation_generation(game_id, perspective) != expected_generation:
            raise DiscardedWorkRefused(
                f"homeworld evidence write refused for game {game_id} perspective {perspective}: "
                "its inputs were invalidated while it was computed"
            )

    def _stored_turn_numbers(self, game_id: int, perspective: int) -> list[int]:
        """The raw storage listing, which keeps a superseded pre-host turn N.

        Analytics stored at N therefore stay reachable for deletion.
        """
        return list_int_segments(self._storage, perspective_turns_prefix(game_id, perspective))

    def _bump_generations_for_game(self, game_id: int) -> None:
        with self._generation_lock:
            for (stored_game_id, perspective), value in list(self._invalidation_generation.items()):
                if stored_game_id == game_id:
                    self._invalidation_generation[(stored_game_id, perspective)] = value + 1
