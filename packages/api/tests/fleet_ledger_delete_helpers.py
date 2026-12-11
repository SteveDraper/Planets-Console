"""The fleet side of a turn write, run through the invalidation service."""

from __future__ import annotations

from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.callback_containment import FailureCollector
from api.models.turn_write import TurnWrite
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import NO_STORED_TURNS, SettingsOnlyTurnFacts


def fleet_only_invalidation(fleet: FleetSnapshotPersistenceService) -> InferenceInvalidationService:
    """The service over ``fleet`` with no scores rows, whose turn writes never widen."""
    return InferenceInvalidationService(
        InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
        stored_turn_facts=SettingsOnlyTurnFacts(NO_STORED_TURNS),
        fleet_persistence=fleet,
    )


def invalidate_fleet_for_turn_write(
    fleet: FleetSnapshotPersistenceService, game_id: int, perspective: int, turn_number: int
) -> None:
    """Invalidate ``fleet`` as storing ``turn_number`` does, waking nothing."""
    invalidation = fleet_only_invalidation(fleet)
    failures = FailureCollector()
    plan = invalidation.plan_turn_write(TurnWrite(game_id, perspective, turn_number))
    invalidation.invalidate_for_turn_write(plan, failures)
    assert failures.first_error is None
