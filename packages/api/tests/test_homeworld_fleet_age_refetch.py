"""Chain-exact fleet-age refetch check for the homeworld locator map."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.homeworld_locator.fleet_age_refetch import (
    FleetAgeRefetchCheck,
    fleet_age_refetch_check,
)
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.models.game import TurnInfo
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import turn_settings_from

from tests.test_homeworld_evidence_refine import _baseline_state
from tests.test_homeworld_fleet_age_stale import (
    GAME_ID,
    PERSPECTIVE,
    _accelerated_ladder,
    _record,
)


def _persistence(
    turns: dict[int, TurnInfo],
    *,
    baseline_turn: int = 1,
    changed_turns: tuple[int, ...] = (),
) -> HomeworldLocatorPersistenceService:
    persistence = HomeworldLocatorPersistenceService(MemoryAssetBackend(initial={}))
    persistence.put_game_state(
        GAME_ID,
        replace(_baseline_state(turns[baseline_turn].settings), baseline_turn=baseline_turn),
    )
    for turn in changed_turns:
        _record(persistence, turn)
    return persistence


def _check(
    persistence: HomeworldLocatorPersistenceService,
    turns: dict[int, TurnInfo],
    *,
    turn: int,
    observed_generation: int | None,
) -> FleetAgeRefetchCheck:
    return fleet_age_refetch_check(
        persistence,
        turn_settings_from(turns.get),
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        turn=turn,
        observed_generation=observed_generation,
    )


# accelerated, baseline, changed turns, shown turn, served generation, expected stale
CHECK_CASES = (
    # N = 3: turn 3 is on 4's chain (1 -> 3 -> 4); the window turn 2 is not.
    (3, 1, (3,), 4, 0, True),
    (3, 1, (2,), 4, 0, False),
    (3, 1, (2,), 2, 0, True),
    # The served aggregate already observed every change.
    (3, 1, (3, 2), 4, 2, False),
    # Below a degraded baseline (N = 5, baseline 3) the shown turn reads the floor.
    (5, 3, (2,), 2, 0, False),
    (5, 3, (3,), 2, 0, True),
)


@pytest.mark.parametrize(
    ("accelerated", "baseline", "changed_turns", "turn", "served", "expected"),
    CHECK_CASES,
)
def test_check_judges_the_served_aggregate_along_the_shown_chain(
    accelerated: int,
    baseline: int,
    changed_turns: tuple[int, ...],
    turn: int,
    served: int,
    expected: bool,
) -> None:
    turns = _accelerated_ladder(5, accelerated=accelerated)
    persistence = _persistence(turns, baseline_turn=baseline, changed_turns=changed_turns)

    check = _check(persistence, turns, turn=turn, observed_generation=served)

    assert check == FleetAgeRefetchCheck(is_stale=expected, generation=len(changed_turns))


def test_check_without_a_served_generation_answers_only_the_clock() -> None:
    turns = _accelerated_ladder(4)
    persistence = _persistence(turns, changed_turns=(3, 4))

    assert _check(persistence, turns, turn=4, observed_generation=None) == FleetAgeRefetchCheck(
        is_stale=False,
        generation=2,
    )


def test_check_is_not_stale_when_the_shown_turn_has_no_aggregate_to_show() -> None:
    turns = _accelerated_ladder(4)
    persistence = _persistence(turns, changed_turns=(3,))
    expected = FleetAgeRefetchCheck(is_stale=False, generation=1)

    unstored_turn = {number: turn for number, turn in turns.items() if number != 4}
    assert _check(persistence, unstored_turn, turn=4, observed_generation=0) == expected

    unstored_baseline = {number: turn for number, turn in turns.items() if number != 1}
    assert _check(persistence, unstored_baseline, turn=4, observed_generation=0) == expected

    inactive = turns | {4: replace(turns[4], settings=replace(turns[4].settings, nohomeworld=True))}
    assert _check(persistence, inactive, turn=4, observed_generation=0) == expected

    no_game_state = HomeworldLocatorPersistenceService(MemoryAssetBackend(initial={}))
    _record(no_game_state, 3)
    assert _check(no_game_state, turns, turn=4, observed_generation=0) == expected
