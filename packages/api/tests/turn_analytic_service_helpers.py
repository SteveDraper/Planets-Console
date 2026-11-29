"""Build a ``TurnAnalyticService`` over test turn reads with every dependency explicit."""

from __future__ import annotations

from collections.abc import Callable

from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.scores.hull_mask_overrides import HullMaskOverrides
from api.compute.runtime import peek_compute_orchestrator
from api.planets_nu import PlanetsNuClient
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.turn_analytic_service import TurnAnalyticService
from api.services.turn_load_service import TurnLoadService
from api.storage.base import StorageBackend


def turn_analytic_service_over(
    turns: TurnLoadService,
    storage: StorageBackend,
    *,
    planets_client_factory: Callable[[], PlanetsNuClient],
    homeworld_persistence: HomeworldLocatorPersistenceService | None = None,
) -> TurnAnalyticService:
    """A service over ``turns`` (often a fake) whose other dependencies live on ``storage``.

    Tests that do not need a whole service stack use this so that a fake turn
    loader can stand in for ``TurnLoadService``. ``homeworld_persistence``
    defaults to a fresh service over ``storage``.
    """
    fleet_persistence = FleetSnapshotPersistenceService(storage)
    inference_persistence = InferenceRowPersistenceService(storage)
    inference_invalidation = InferenceInvalidationService(
        inference_persistence,
        fleet_persistence=fleet_persistence,
        orchestrator=peek_compute_orchestrator,
    )
    scheduler = InferenceRowScheduler()
    inference_invalidation.bind_scheduler(scheduler)
    return TurnAnalyticService(
        turns,
        storage=storage,
        mask_overrides=HullMaskOverrides(storage),
        inference_persistence=inference_persistence,
        inference_invalidation=inference_invalidation,
        inference_scheduler=scheduler,
        fleet_persistence=fleet_persistence,
        homeworld_persistence=homeworld_persistence or HomeworldLocatorPersistenceService(storage),
        planets_client_factory=planets_client_factory,
    )
