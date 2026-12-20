"""The stored-turn reader caches each turn's ship id census and each shell's opening evidence.

Both are read from visible stored turns without normalizing and without filling
the ``TurnInfo`` cache, and are dropped by the writes they depend on. Game 691384
turn 4 omits its scoreboard change columns, so a normalizing decode would read turn 3.
"""

from __future__ import annotations

import threading

from api.compute.turn_cache import TurnInfoCache
from api.concepts.ship_id_holds import OPENING_TURN, OpeningStarterEvidence, ShipIdCensus
from api.serialization.turn import turn_info_to_json
from api.services.stored_turn_info_reader import StoredTurnInfoReader, turn_store_key
from api.storage.base import JSONValue
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.game_info_test_helpers import host_processed_turn_as

from tests.scoreboard_691384_fixtures import (
    GAME_ID,
    OMITTING_TURN,
    PERSPECTIVE,
    PRIOR_TURN,
    raw_turn_691384,
    store_turn_691384,
)

OMITTING_KEY = turn_store_key(GAME_ID, PERSPECTIVE, OMITTING_TURN)
PRIOR_KEY = turn_store_key(GAME_ID, PERSPECTIVE, PRIOR_TURN)
OPENING_KEY = turn_store_key(GAME_ID, PERSPECTIVE, OPENING_TURN)


class _CountingStorage(MemoryAssetBackend):
    """Counts reads per key; can hold the next read of one key until released."""

    def __init__(self) -> None:
        super().__init__(initial={})
        self.reads: dict[str, int] = {}
        self.paused_key: str | None = None
        self.read_started = threading.Event()
        self.release = threading.Event()

    def get(self, key: str) -> JSONValue:
        self.reads[key] = self.reads.get(key, 0) + 1
        value = super().get(key)
        if key == self.paused_key:
            self.paused_key = None
            self.read_started.set()
            assert self.release.wait(timeout=5)
        return value


def _storage(*turn_numbers: int) -> _CountingStorage:
    storage = _CountingStorage()
    for turn_number in turn_numbers:
        store_turn_691384(storage, turn_number)
    return storage


def _store_opening_turn(storage: MemoryAssetBackend) -> None:
    opening = host_processed_turn_as(raw_turn_691384(PRIOR_TURN), OPENING_TURN)
    storage.put(OPENING_KEY, turn_info_to_json(opening))


def _assert_census_of(census: ShipIdCensus | None, turn_number: int) -> None:
    expected = ShipIdCensus.of(raw_turn_691384(turn_number))
    assert census is not None
    assert census.hull_by_id == expected.hull_by_id
    assert census.built_turn_by_id == expected.built_turn_by_id
    assert dict(census.class_counts) == dict(expected.class_counts)


def _read_while_paused(storage: _CountingStorage, key: str, read, write) -> None:
    """Run ``read`` on a thread, hold its storage read of ``key``, and ``write`` meanwhile."""
    storage.paused_key = key
    filler = threading.Thread(target=read)
    filler.start()
    assert storage.read_started.wait(timeout=5)
    write()
    storage.release.set()
    filler.join(timeout=5)


def test_census_is_the_visible_turns_census_and_is_cached() -> None:
    storage = _storage(PRIOR_TURN, OMITTING_TURN)
    reader = StoredTurnInfoReader(storage, TurnInfoCache())

    _assert_census_of(reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN), OMITTING_TURN)
    _assert_census_of(reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN), OMITTING_TURN)

    assert storage.reads[OMITTING_KEY] == 1


def test_census_fill_installs_nothing_and_decodes_no_prior() -> None:
    storage = _storage(PRIOR_TURN, OMITTING_TURN)
    cache = TurnInfoCache()
    reader = StoredTurnInfoReader(storage, cache)

    reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN)

    assert cache.peek(GAME_ID, PERSPECTIVE, OMITTING_TURN) is None
    assert PRIOR_KEY not in storage.reads


def test_census_fill_reuses_a_cached_turn() -> None:
    storage = _storage(PRIOR_TURN, OMITTING_TURN)
    reader = StoredTurnInfoReader(storage, TurnInfoCache())
    reader.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN)
    reads_before = dict(storage.reads)

    _assert_census_of(reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN), OMITTING_TURN)

    assert storage.reads == reads_before


def test_census_of_a_turn_not_stored_is_none_and_not_cached() -> None:
    storage = _storage()
    reader = StoredTurnInfoReader(storage)

    assert reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN) is None
    store_turn_691384(storage, OMITTING_TURN)

    _assert_census_of(reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN), OMITTING_TURN)


def test_turn_write_drops_only_that_turns_census() -> None:
    storage = _storage(PRIOR_TURN, OMITTING_TURN)
    reader = StoredTurnInfoReader(storage)
    reader.ship_id_census(GAME_ID, PERSPECTIVE, PRIOR_TURN)
    reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN)

    reader.record_turn_write(GAME_ID, PERSPECTIVE, PRIOR_TURN)
    reader.ship_id_census(GAME_ID, PERSPECTIVE, PRIOR_TURN)
    reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN)

    assert storage.reads[PRIOR_KEY] == 2
    assert storage.reads[OMITTING_KEY] == 1


def test_game_info_write_drops_the_games_censuses() -> None:
    storage = _storage(OMITTING_TURN)
    reader = StoredTurnInfoReader(storage)
    reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN)

    reader.record_game_info_write(GAME_ID)
    reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN)

    assert storage.reads[OMITTING_KEY] == 2


def test_census_fill_overlapping_its_turns_write_is_returned_but_not_cached() -> None:
    storage = _storage(OMITTING_TURN)
    reader = StoredTurnInfoReader(storage)
    filled: list[ShipIdCensus | None] = []

    _read_while_paused(
        storage,
        OMITTING_KEY,
        lambda: filled.append(reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN)),
        lambda: reader.record_turn_write(GAME_ID, PERSPECTIVE, OMITTING_TURN),
    )
    reader.ship_id_census(GAME_ID, PERSPECTIVE, OMITTING_TURN)

    _assert_census_of(filled[0], OMITTING_TURN)
    assert storage.reads[OMITTING_KEY] == 2


def test_opening_evidence_is_read_from_turn_1_once() -> None:
    storage = _storage()
    _store_opening_turn(storage)
    cache = TurnInfoCache()
    reader = StoredTurnInfoReader(storage, cache)

    first = reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)
    second = reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)

    opening = host_processed_turn_as(raw_turn_691384(PRIOR_TURN), OPENING_TURN)
    assert first == OpeningStarterEvidence.of(opening)
    assert second == first
    assert storage.reads[OPENING_KEY] == 1
    assert cache.peek(GAME_ID, PERSPECTIVE, OPENING_TURN) is None


def test_opening_evidence_without_turn_1_is_none_and_not_cached() -> None:
    storage = _storage()
    reader = StoredTurnInfoReader(storage)

    assert reader.opening_starter_evidence(GAME_ID, PERSPECTIVE) is None
    _store_opening_turn(storage)

    assert reader.opening_starter_evidence(GAME_ID, PERSPECTIVE) is not None


def test_opening_evidence_is_dropped_by_a_turn_1_write_only() -> None:
    storage = _storage()
    _store_opening_turn(storage)
    reader = StoredTurnInfoReader(storage)
    reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)

    reader.record_turn_write(GAME_ID, PERSPECTIVE, OMITTING_TURN)
    reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)
    assert storage.reads[OPENING_KEY] == 1

    reader.record_turn_write(GAME_ID, PERSPECTIVE, OPENING_TURN)
    reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)
    assert storage.reads[OPENING_KEY] == 2


def test_game_info_write_drops_the_games_opening_evidence() -> None:
    storage = _storage()
    _store_opening_turn(storage)
    reader = StoredTurnInfoReader(storage)
    reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)

    reader.record_game_info_write(GAME_ID)
    reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)

    assert storage.reads[OPENING_KEY] == 2


def test_opening_evidence_fill_overlapping_a_turn_1_write_is_not_cached() -> None:
    storage = _storage()
    _store_opening_turn(storage)
    reader = StoredTurnInfoReader(storage)
    filled: list[OpeningStarterEvidence | None] = []

    _read_while_paused(
        storage,
        OPENING_KEY,
        lambda: filled.append(reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)),
        lambda: reader.record_turn_write(GAME_ID, PERSPECTIVE, OPENING_TURN),
    )
    reader.opening_starter_evidence(GAME_ID, PERSPECTIVE)

    assert filled[0] is not None
    assert storage.reads[OPENING_KEY] == 2
