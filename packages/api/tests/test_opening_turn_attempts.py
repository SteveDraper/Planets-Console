"""The process record of best-effort opening-turn fetches, owned by the stored-turn reader."""

from __future__ import annotations

from api.analytics.turn_roster import iter_turn_players
from api.services.opening_turn_attempts import OpeningTurnAttempts
from api.services.stored_turn_info_reader import StoredTurnInfoReader
from api.storage.memory_asset import MemoryAssetBackend

from tests.scoreboard_691384_fixtures import (
    GAME_ID,
    PERSPECTIVE,
    PRIOR_TURN,
    raw_turn_691384,
    store_turn_691384,
)

OTHER_GAME_ID = GAME_ID + 1


def test_a_failure_is_remembered_per_shell():
    attempts = OpeningTurnAttempts()

    attempts.record_opening_turn_failure(GAME_ID, PERSPECTIVE)

    assert attempts.opening_turn_failed(GAME_ID, PERSPECTIVE)
    assert not attempts.opening_turn_failed(GAME_ID, PERSPECTIVE + 1)


def test_a_shell_has_one_posted_fetch_in_flight_until_it_ends():
    attempts = OpeningTurnAttempts()

    assert attempts.begin_posted_fetch(GAME_ID, PERSPECTIVE)
    assert not attempts.begin_posted_fetch(GAME_ID, PERSPECTIVE)
    assert attempts.begin_posted_fetch(GAME_ID, PERSPECTIVE + 1)
    attempts.end_posted_fetch(GAME_ID, PERSPECTIVE)
    assert attempts.begin_posted_fetch(GAME_ID, PERSPECTIVE)


def test_a_game_info_write_forgets_that_games_failures_and_keeps_its_marks():
    reader = StoredTurnInfoReader(MemoryAssetBackend(initial={}))
    attempts = reader.opening_turn_attempts
    attempts.record_opening_turn_failure(GAME_ID, PERSPECTIVE)
    attempts.record_opening_turn_failure(OTHER_GAME_ID, PERSPECTIVE)
    assert attempts.begin_posted_fetch(GAME_ID, PERSPECTIVE)

    reader.record_game_info_write(GAME_ID)

    assert not attempts.opening_turn_failed(GAME_ID, PERSPECTIVE)
    assert attempts.opening_turn_failed(OTHER_GAME_ID, PERSPECTIVE)
    assert not attempts.begin_posted_fetch(GAME_ID, PERSPECTIVE)


def test_the_roster_is_the_stored_turns_players_and_empty_when_not_stored():
    storage = MemoryAssetBackend(initial={})
    store_turn_691384(storage, PRIOR_TURN)
    reader = StoredTurnInfoReader(storage)

    expected = frozenset(player.id for player in iter_turn_players(raw_turn_691384(PRIOR_TURN)))

    assert reader.roster_player_ids(GAME_ID, PERSPECTIVE, PRIOR_TURN) == expected
    assert expected
    assert reader.roster_player_ids(GAME_ID, PERSPECTIVE, PRIOR_TURN + 50) == frozenset()
