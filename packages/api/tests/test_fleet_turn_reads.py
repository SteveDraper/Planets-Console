"""Fleet turn reads, and the fleet turn context built from them."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.injected_services import lookup_fleet_compute_services
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.turn_context import (
    BoundFleetTurnReads,
    FleetTurnContext,
    FleetTurnReads,
    with_memoized_turn_loads,
)
from api.concepts.ship_id_holds import HolderIdentity, ShipIdCensus, ShipIdClaim
from api.concepts.turn_component_catalog import hulls_by_id
from api.models.game import TurnInfo
from api.services.stack import build_service_stack
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import PROCESS_SCOPE_NODE_VIEWS
from api_test_support.fleet_compute_services_helpers import (
    build_ephemeral_fleet_compute_services,
    fleet_turn_reads_over,
)

from tests.fleet_fixtures import fleet_turn_context, single_ship_turn
from tests.scoreboard_691384_fixtures import (
    GAME_ID,
    OMITTING_TURN,
    PERSPECTIVE,
    PRIOR_TURN,
    raw_turn_691384,
    store_turn_691384,
)

WARSHIP_HULL_ID = 1
FREIGHTER_HULL_ID = 15
SHIP_ID = 4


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


def _turn(turn_number: int, *ships: tuple[int, int]) -> TurnInfo:
    """An accelerated-start turn whose live ships are (ship id, hull id) pairs."""
    template = single_ship_turn(turn_number=turn_number, ship_id=1, owner_id=2, x=1000, y=1000)
    ship = template.ships[0]
    return replace(
        template,
        settings=replace(template.settings, acceleratedturns=3),
        ships=[replace(ship, id=ship_id, hullid=hull_id, turn=0) for ship_id, hull_id in ships],
    )


def _warship_claim(turn: TurnInfo) -> ShipIdClaim:
    return ShipIdClaim(
        ship_id=SHIP_ID,
        identity=HolderIdentity.of(WARSHIP_HULL_ID, None, hulls_by_id(turn)),
    )


def test_bound_reads_are_fleet_turn_reads() -> None:
    assert isinstance(fleet_turn_reads_over(lambda _turn_number: None), FleetTurnReads)


def test_context_cannot_be_constructed_without_ship_id_holds() -> None:
    with pytest.raises(TypeError):
        FleetTurnContext(turn=_turn(10), max_ship_id_bound=None)  # type: ignore[call-arg]


def test_build_holds_ship_ids_over_the_reads_censuses() -> None:
    shell = _turn(10)
    stored = {6: _turn(6, (SHIP_ID, FREIGHTER_HULL_ID)), 10: shell}

    context = FleetTurnContext.build(shell, fleet_turn_reads_over(stored.get))

    assert context.turn is shell
    assert context.ship_id_holds.other_holder_turn_since(_warship_claim(shell), 4) == 6


def test_fixture_context_holds_only_the_given_censuses() -> None:
    shell = _turn(10)
    census = ShipIdCensus.of(_turn(6, (SHIP_ID, FREIGHTER_HULL_ID)))

    assert (
        fleet_turn_context(shell).ship_id_holds.other_holder_turn_since(_warship_claim(shell), 4)
        is None
    )
    assert (
        fleet_turn_context(shell, censuses={6: census}).ship_id_holds.other_holder_turn_since(
            _warship_claim(shell), 4
        )
        == 6
    )


def test_memoized_turn_loads_read_each_turn_once_and_keep_the_other_reads() -> None:
    requested: list[int] = []

    def load_turn(turn_number: int) -> TurnInfo | None:
        requested.append(turn_number)
        return None

    turns = BoundFleetTurnReads(
        load_turn=load_turn,
        ship_id_census=lambda _turn_number: None,
        opening_starter_evidence=lambda: None,
    )
    memoized = with_memoized_turn_loads(turns)

    assert memoized.load_turn(3) is None
    assert memoized.load_turn(3) is None
    assert requested == [3]
    assert memoized.ship_id_census is turns.ship_id_census
    assert memoized.opening_starter_evidence is turns.opening_starter_evidence
