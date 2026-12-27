"""Which homeworld changes are evidence losses: state writes, and deleted state and aggregates."""

from __future__ import annotations

import pytest
from api.analytics.fleet.ledger_persisted_event import FleetAgeIdentityChanged
from api.analytics.homeworld_locator.assertions import upsert_location_assertion
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.analytics.homeworld_locator.types import (
    HomeworldEvidenceAggregate,
    HomeworldLocatorGameState,
)

from tests.storage_failure_helpers import FailingDeleteBackend

GAME_ID = 628580
PERSPECTIVE = 1
OTHER_PERSPECTIVE = 2

STATE = HomeworldLocatorGameState(candidates=(), baseline_turn=1, baseline_degraded=False)


@pytest.fixture
def backend() -> FailingDeleteBackend:
    return FailingDeleteBackend()


@pytest.fixture
def homeworld(backend) -> HomeworldLocatorPersistenceService:
    return HomeworldLocatorPersistenceService(backend)


def _aggregate(turn: int) -> HomeworldEvidenceAggregate:
    return HomeworldEvidenceAggregate(turn=turn, baseline_turn=1, fleet_age_observed_generation=0)


def _losses(homeworld: HomeworldLocatorPersistenceService, *key: int) -> int:
    return homeworld.evidence_losses.counts((key,))[0]


def _put_aggregates(homeworld: HomeworldLocatorPersistenceService, *turns: int) -> None:
    for turn in turns:
        homeworld.put_evidence_aggregate(GAME_ID, PERSPECTIVE, _aggregate(turn))


def test_every_write_of_the_game_state_is_a_loss_for_the_game(homeworld):
    homeworld.put_game_state(GAME_ID, STATE)
    homeworld.put_baseline(GAME_ID, OTHER_PERSPECTIVE, STATE, _aggregate(1))

    assert _losses(homeworld, GAME_ID) == 2
    assert _losses(homeworld, GAME_ID, PERSPECTIVE) == 0
    assert _losses(homeworld, GAME_ID, OTHER_PERSPECTIVE) == 0


def test_clearing_the_game_state_is_a_loss_only_when_there_was_one(homeworld):
    homeworld.invalidate_inferred_game_state(GAME_ID)
    assert _losses(homeworld, GAME_ID) == 0

    homeworld.put_game_state(GAME_ID, STATE)
    homeworld.invalidate_inferred_game_state(GAME_ID)
    assert homeworld.get_game_state(GAME_ID) is None
    assert _losses(homeworld, GAME_ID) == 2


def test_resetting_an_asserted_game_state_is_a_loss(homeworld):
    homeworld.put_game_state(GAME_ID, upsert_location_assertion(STATE, planet_id=10, turn=1))

    assert homeworld.invalidate_inferred_game_state(GAME_ID) is not None
    assert _losses(homeworld, GAME_ID) == 2


def test_deleting_aggregates_is_one_loss_per_file_removed(homeworld):
    _put_aggregates(homeworld, 3, 4, 5)

    assert homeworld.invalidate_evidence_from_turn(GAME_ID, PERSPECTIVE, 4) == [4, 5]
    assert homeworld.invalidate_evidence_from_turn(GAME_ID, PERSPECTIVE, 4) == []
    assert _losses(homeworld, GAME_ID, PERSPECTIVE) == 2
    assert _losses(homeworld, GAME_ID, OTHER_PERSPECTIVE) == 0
    assert _losses(homeworld, GAME_ID) == 0


def test_an_aggregate_delete_failing_partway_counts_the_files_already_removed(homeworld, backend):
    _put_aggregates(homeworld, 3, 4)
    backend.failing_key = homeworld.evidence_document_key(GAME_ID, PERSPECTIVE, 4)

    with pytest.raises(OSError):
        homeworld.invalidate_evidence_from_turn(GAME_ID, PERSPECTIVE, 3)

    assert _losses(homeworld, GAME_ID, PERSPECTIVE) == 1


def test_a_move_of_the_fleet_age_clock_is_not_a_loss(homeworld):
    homeworld.record_fleet_age_identity_changed(
        FleetAgeIdentityChanged(game_id=GAME_ID, perspective=PERSPECTIVE, turn=3, player_id=8)
    )

    assert _losses(homeworld, GAME_ID) == 0
    assert _losses(homeworld, GAME_ID, PERSPECTIVE) == 0
