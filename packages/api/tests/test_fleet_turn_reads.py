"""Fleet compute services carry the stored-turn reads a fleet turn context is built from."""

from __future__ import annotations

from api.analytics.fleet.injected_services import lookup_fleet_compute_services
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.turn_context import FleetTurnReads
from api.concepts.ship_id_holds import ShipIdCensus
from api.services.stack import build_service_stack
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import PROCESS_SCOPE_NODE_VIEWS
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.scoreboard_691384_fixtures import (
    GAME_ID,
    OMITTING_TURN,
    PERSPECTIVE,
    PRIOR_TURN,
    raw_turn_691384,
    store_turn_691384,
)


def test_ephemeral_services_are_fleet_turn_reads_over_their_turns() -> None:
    turn = raw_turn_691384(PRIOR_TURN)
    services = build_ephemeral_fleet_compute_services(
        turn,
        persistence=FleetSnapshotPersistenceService(MemoryAssetBackend(initial={})),
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
        stored_turns={PRIOR_TURN: turn},
    )

    assert isinstance(services, FleetTurnReads)
    census = services.ship_id_census(PRIOR_TURN)
    assert census is not None
    assert dict(census.class_counts) == dict(ShipIdCensus.of(turn).class_counts)
    assert services.ship_id_census(OMITTING_TURN) is None
    assert services.opening_starter_evidence() is None


def test_production_services_read_censuses_through_the_stored_turn_reader() -> None:
    storage = MemoryAssetBackend(initial={})
    store_turn_691384(storage, PRIOR_TURN)
    store_turn_691384(storage, OMITTING_TURN)
    stack = build_service_stack(storage)

    services = lookup_fleet_compute_services(
        stack.analytics.export_query_context(GAME_ID, PERSPECTIVE, OMITTING_TURN)
    )

    assert isinstance(services, FleetTurnReads)
    census = services.ship_id_census(OMITTING_TURN)
    assert census is not None
    expected = ShipIdCensus.of(raw_turn_691384(OMITTING_TURN))
    assert dict(census.class_counts) == dict(expected.class_counts)
    assert services.ship_id_census(OMITTING_TURN) is census
    assert services.opening_starter_evidence() is None
