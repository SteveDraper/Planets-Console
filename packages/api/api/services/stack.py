"""Constructors for the Core service dependency graph over a storage backend.

This module only builds graphs. The process stack every entry point shares is
owned by ``api.storage_factory.get_process_service_stack``.
"""

from typing import NamedTuple

from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.homeworld_locator.fleet_age_refetch import wire_fleet_age_identity_changed
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.analytics.military_score_inference.inference_scheduler import (
    create_inference_row_scheduler,
)
from api.analytics.on_walk_live import submit_on_walks_for_live_streams
from api.analytics.scores.hull_mask_overrides import HullMaskOverrides
from api.compute.runtime import peek_compute_orchestrator
from api.compute.turn_cache import TurnInfoCache
from api.concepts.homeworld_layout import homeworld_settings_fingerprint
from api.models.game import GameInfo
from api.models.turn_write import TurnWrite
from api.services.credential_service import CredentialService
from api.services.game_service import GameService
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.league_team_directory import LeagueTeamDirectoryService
from api.services.load_all_turns import LoadAllTurnsService
from api.services.stored_turn_info_reader import StoredTurnFacts, StoredTurnInfoReader
from api.services.turn_analytic_service import AnalyticStateServices, TurnAnalyticService
from api.services.turn_concept_service import TurnConceptService
from api.services.turn_load_service import TurnLoadService
from api.services.turn_stored_fan_out import TurnStoredFanOut
from api.storage.base import StorageBackend


class ServiceStack(NamedTuple):
    """Process service graph for one storage backend."""

    games: GameService
    turns: TurnLoadService
    load_all: LoadAllTurnsService
    concepts: TurnConceptService
    analytics: TurnAnalyticService
    credentials: CredentialService
    league_teams: LeagueTeamDirectoryService


def build_analytic_state_services(
    storage: StorageBackend, *, stored_turn_facts: StoredTurnFacts
) -> AnalyticStateServices:
    """Analytic persistence, invalidation and the scores scheduler over ``storage``, wired.

    ``stored_turn_facts`` reads the stored turns (settings, prior dependence and
    board owners); the service stack passes the turn loader's stored-turn reader.
    """
    fleet_persistence = FleetSnapshotPersistenceService(storage)
    homeworld_persistence = HomeworldLocatorPersistenceService(storage)
    wire_fleet_age_identity_changed(fleet_persistence, homeworld_persistence)
    inference_persistence = InferenceRowPersistenceService(storage)
    inference_invalidation = InferenceInvalidationService(
        inference_persistence,
        scheduler=None,
        stored_turn_facts=stored_turn_facts,
        fleet_persistence=fleet_persistence,
        orchestrator=peek_compute_orchestrator,
    )
    inference_invalidation.wire_fleet_invalidation_to_persistence()
    inference_invalidation.wire_scores_invalidation_to_fleet_persistence()

    def on_held_solutions_updated(session) -> None:
        inference_invalidation.on_inference_evidence_updated(
            session.game_id,
            session.perspective,
            session.turn_number,
            session.player_id,
            durable=False,
        )

    inference_scheduler = create_inference_row_scheduler(
        on_held_solutions_updated=on_held_solutions_updated,
    )
    inference_invalidation.bind_scheduler(inference_scheduler)
    return AnalyticStateServices(
        storage=storage,
        mask_overrides=HullMaskOverrides(storage, stored_rows=inference_persistence),
        inference_persistence=inference_persistence,
        inference_invalidation=inference_invalidation,
        inference_scheduler=inference_scheduler,
        fleet_persistence=fleet_persistence,
        homeworld_persistence=homeworld_persistence,
        turn_settings=stored_turn_facts.settings,
    )


def build_service_stack(storage: StorageBackend) -> ServiceStack:
    credentials = CredentialService(storage)
    stored_turns = StoredTurnInfoReader(storage, TurnInfoCache())
    analytic_state = build_analytic_state_services(storage, stored_turn_facts=stored_turns)
    homeworld_persistence = analytic_state.homeworld_persistence
    fleet_persistence = analytic_state.fleet_persistence

    def on_game_info_refreshed(
        game_id: int,
        previous: GameInfo | None,
        updated: GameInfo,
    ) -> None:
        stored_turns.record_game_info_write(game_id)
        if previous is None:
            return
        if homeworld_settings_fingerprint(previous.settings) == homeworld_settings_fingerprint(
            updated.settings
        ):
            return
        homeworld_persistence.invalidate_inferred_game_state(game_id)

    games = GameService(
        storage,
        credentials,
        on_game_info_refreshed=on_game_info_refreshed,
        on_backfill_enabled=submit_on_walks_for_live_streams,
    )
    league_teams = LeagueTeamDirectoryService(storage, games)

    def invalidate_fleet_ledgers(write: TurnWrite) -> None:
        fleet_persistence.invalidate_for_turn_write(
            write.game_id, write.perspective, write.turn_number
        )

    def invalidate_homeworld_evidence(write: TurnWrite) -> None:
        homeworld_persistence.invalidate_evidence_from_turn(
            write.game_id, write.perspective, write.turn_number
        )

    turn_stored = TurnStoredFanOut(
        analytic_state.inference_invalidation,
        (invalidate_fleet_ledgers, invalidate_homeworld_evidence),
        peek_compute_orchestrator,
    )
    turns = TurnLoadService(
        storage,
        credentials,
        games,
        stored_turns=stored_turns,
        on_turn_stored=turn_stored.on_turn_stored,
    )
    load_all = LoadAllTurnsService(credentials, games, turns)
    concepts = TurnConceptService(turns)
    analytics = TurnAnalyticService(turns, analytic_state, orchestrator=peek_compute_orchestrator)
    return ServiceStack(
        games=games,
        turns=turns,
        load_all=load_all,
        concepts=concepts,
        analytics=analytics,
        credentials=credentials,
        league_teams=league_teams,
    )


def build_game_credential_services(
    storage: StorageBackend,
) -> tuple[GameService, CredentialService]:
    """CredentialService and GameService for ``storage`` (stored-game listing and login probe)."""
    credentials = CredentialService(storage)
    games = GameService(storage, credentials)
    return games, credentials
