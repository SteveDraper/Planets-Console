"""A superseded pre-host turn N is hidden from turn-content reads, not from settings reads.

Game 628580 reshaped to N=5. Pre-host turn N has ``game.turn`` 1; the host-processed
turn N has ``game.turn`` N. Turns 2..N-1 are pre-host forever and never hidden.
"""

from __future__ import annotations

import pytest
from api.compute.turn_cache import TurnInfoCache
from api.errors import NotFoundError, ValidationError
from api.serialization.turn import turn_info_from_json
from api.services import stored_turn_info_reader
from api.services.stored_turn_info_reader import StoredTurnInfoReader, turn_store_key
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.game_info_test_helpers import (
    accelerated_game_info_json,
    accelerated_turn_json,
    load_turn_sample_json,
)

GAME_ID = 628580
PERSPECTIVE = 1
N = 5
INFO_KEY = f"games/{GAME_ID}/info"


class CountingBackend(MemoryAssetBackend):
    """A memory backend that records every key it is asked for."""

    def __init__(self) -> None:
        super().__init__(initial={})
        self.gets: list[str] = []

    def get(self, key: str):
        self.gets.append(key)
        return super().get(key)


def _info(*, is_closed: bool, accelerated_turns: int = N) -> dict:
    game_turn = accelerated_turns + 2 if is_closed else 1
    return accelerated_game_info_json(
        accelerated_turns=accelerated_turns, game_turn=game_turn, player_turns=(N, N, N)
    )


def _turn(turn_number: int, *, game_turn: int, accelerated_turns: int = N) -> dict:
    return accelerated_turn_json(
        load_turn_sample_json(),
        turn_number=turn_number,
        game_turn=game_turn,
        accelerated_turns=accelerated_turns,
    )


def _store_turn(backend: MemoryAssetBackend, turn_number: int, *, game_turn: int) -> None:
    backend.put(
        turn_store_key(GAME_ID, PERSPECTIVE, turn_number), _turn(turn_number, game_turn=game_turn)
    )


def _accelerated_game(*, is_closed: bool) -> CountingBackend:
    """Info, turn 1, history turns 2..N-1 and the pre-host turn N."""
    backend = CountingBackend()
    backend.put(INFO_KEY, _info(is_closed=is_closed))
    for turn_number in range(1, N + 1):
        _store_turn(backend, turn_number, game_turn=1)
    return backend


@pytest.fixture
def turn_info_cache() -> TurnInfoCache:
    return TurnInfoCache()


def _reader(backend, cache: TurnInfoCache) -> StoredTurnInfoReader:
    return StoredTurnInfoReader(backend, lambda: cache)


class TestClosedGameHidesPreHostTurnN:
    def test_get_raises_not_found_and_caches_nothing(self, turn_info_cache) -> None:
        reader = _reader(_accelerated_game(is_closed=True), turn_info_cache)

        with pytest.raises(NotFoundError, match="superseded pre-host turn"):
            reader.get_turn_info(GAME_ID, PERSPECTIVE, N)

        assert turn_info_cache.peek(GAME_ID, PERSPECTIVE, N) is None

    def test_stored_check_and_listings_leave_it_out(self, turn_info_cache) -> None:
        reader = _reader(_accelerated_game(is_closed=True), turn_info_cache)

        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is False
        assert reader.list_stored_turn_numbers(GAME_ID, PERSPECTIVE) == list(range(1, N))
        assert reader.list_stored_turn_perspectives(GAME_ID, N) == []

    def test_settings_stay_readable(self, turn_info_cache) -> None:
        reader = _reader(_accelerated_game(is_closed=True), turn_info_cache)

        assert reader.settings(GAME_ID, PERSPECTIVE, N).turn == N
        assert turn_info_cache.peek(GAME_ID, PERSPECTIVE, N) is None
        with pytest.raises(NotFoundError):
            reader.get_turn_info(GAME_ID, PERSPECTIVE, N)

    def test_history_turns_with_game_turn_one_are_never_hidden(self, turn_info_cache) -> None:
        reader = _reader(_accelerated_game(is_closed=True), turn_info_cache)

        for turn_number in range(2, N):
            assert reader.get_turn_info(GAME_ID, PERSPECTIVE, turn_number).game.turn == 1
            assert reader.is_stored(GAME_ID, PERSPECTIVE, turn_number) is True

    def test_host_processed_turn_n_is_visible(self, turn_info_cache) -> None:
        backend = _accelerated_game(is_closed=True)
        _store_turn(backend, N, game_turn=N)
        reader = _reader(backend, turn_info_cache)

        assert reader.get_turn_info(GAME_ID, PERSPECTIVE, N).game.turn == N
        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is True
        assert reader.list_stored_turn_perspectives(GAME_ID, N) == [PERSPECTIVE]


class TestOpenGameShowsPreHostTurnN:
    def test_get_stored_check_and_listings_include_it(self, turn_info_cache) -> None:
        reader = _reader(_accelerated_game(is_closed=False), turn_info_cache)

        assert reader.get_turn_info(GAME_ID, PERSPECTIVE, N).game.turn == 1
        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is True
        assert reader.list_stored_turn_numbers(GAME_ID, PERSPECTIVE) == list(range(1, N + 1))
        assert reader.list_stored_turn_perspectives(GAME_ID, N) == [PERSPECTIVE]

    def test_game_info_write_that_closes_the_game_hides_it(self, turn_info_cache) -> None:
        backend = _accelerated_game(is_closed=False)
        reader = _reader(backend, turn_info_cache)
        assert reader.get_turn_info(GAME_ID, PERSPECTIVE, N).game.turn == 1
        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is True

        backend.put(INFO_KEY, _info(is_closed=True))
        reader.record_game_info_write(GAME_ID)

        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is False
        with pytest.raises(NotFoundError):
            reader.get_turn_info(GAME_ID, PERSPECTIVE, N)

    def test_game_with_no_stored_info_shows_it(self, turn_info_cache) -> None:
        backend = _accelerated_game(is_closed=True)
        backend.delete(INFO_KEY)
        reader = _reader(backend, turn_info_cache)

        assert reader.get_turn_info(GAME_ID, PERSPECTIVE, N).game.turn == 1
        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is True


class TestGameInfoReads:
    def test_game_without_accelerated_start_never_reads_info_on_turn_reads(
        self, turn_info_cache
    ) -> None:
        backend = CountingBackend()
        backend.put(INFO_KEY, _info(is_closed=True, accelerated_turns=0))
        for turn_number in (1, 2, 3):
            backend.put(
                turn_store_key(GAME_ID, PERSPECTIVE, turn_number),
                _turn(turn_number, game_turn=turn_number, accelerated_turns=0),
            )
        reader = _reader(backend, turn_info_cache)

        for turn_number in (1, 2, 3):
            reader.get_turn_info(GAME_ID, PERSPECTIVE, turn_number)
            reader.settings(GAME_ID, PERSPECTIVE, turn_number)

        assert INFO_KEY not in backend.gets

    def test_closed_game_reads_info_twice_for_turn_n_reads(self, turn_info_cache) -> None:
        """Once raw for N and once decoded for the facts, however often turn N is read."""
        backend = _accelerated_game(is_closed=True)
        reader = _reader(backend, turn_info_cache)

        for _ in range(3):
            with pytest.raises(NotFoundError):
                reader.get_turn_info(GAME_ID, PERSPECTIVE, N)
            reader.is_stored(GAME_ID, PERSPECTIVE, N)
        reader.get_turn_info(GAME_ID, PERSPECTIVE, 2)

        assert backend.gets.count(INFO_KEY) == 2

    def test_listing_reads_only_the_turn_n_document(self, turn_info_cache) -> None:
        backend = _accelerated_game(is_closed=True)
        reader = _reader(backend, turn_info_cache)

        assert reader.list_stored_turn_numbers(GAME_ID, PERSPECTIVE) == list(range(1, N))

        assert [key for key in backend.gets if key != INFO_KEY] == [
            turn_store_key(GAME_ID, PERSPECTIVE, N)
        ]


@pytest.fixture
def game_info_decodes(monkeypatch) -> list[int]:
    """Game ids whose stored info the reader decodes, in call order."""
    decoded: list[int] = []
    decode = stored_turn_info_reader.read_stored_game_info

    def spy(storage, game_id: int):
        decoded.append(game_id)
        return decode(storage, game_id)

    monkeypatch.setattr(stored_turn_info_reader, "read_stored_game_info", spy)
    return decoded


def _undecodable_info(backend: MemoryAssetBackend) -> None:
    """Keep the stored info's settings but break the rest of its shape."""
    info = backend.get(INFO_KEY)
    del info["game"]
    backend.put(INFO_KEY, info)


class TestStoredChecksDecodeGameInfoOnlyAtTurnN:
    def test_game_without_accelerated_start_never_decodes_info(
        self, turn_info_cache, game_info_decodes
    ) -> None:
        backend = CountingBackend()
        backend.put(INFO_KEY, _info(is_closed=True, accelerated_turns=0))
        for turn_number in (1, 2, 3):
            backend.put(
                turn_store_key(GAME_ID, PERSPECTIVE, turn_number),
                _turn(turn_number, game_turn=turn_number, accelerated_turns=0),
            )
        reader = _reader(backend, turn_info_cache)

        assert reader.list_stored_turn_numbers(GAME_ID, PERSPECTIVE) == [1, 2, 3]
        for turn_number in (1, 2, 3):
            assert reader.is_stored(GAME_ID, PERSPECTIVE, turn_number) is True
            assert reader.list_stored_turn_perspectives(GAME_ID, turn_number) == [PERSPECTIVE]

        assert game_info_decodes == []

    def test_closed_game_decodes_info_only_for_turn_n(
        self, turn_info_cache, game_info_decodes
    ) -> None:
        reader = _reader(_accelerated_game(is_closed=True), turn_info_cache)

        for turn_number in range(1, N):
            assert reader.is_stored(GAME_ID, PERSPECTIVE, turn_number) is True
            assert reader.list_stored_turn_perspectives(GAME_ID, turn_number) == [PERSPECTIVE]
        assert game_info_decodes == []

        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is False
        assert game_info_decodes == [GAME_ID]

    def test_undecodable_info_still_answers_for_turns_other_than_n(self, turn_info_cache) -> None:
        backend = _accelerated_game(is_closed=True)
        _undecodable_info(backend)
        reader = _reader(backend, turn_info_cache)

        for turn_number in range(1, N):
            assert reader.is_stored(GAME_ID, PERSPECTIVE, turn_number) is True
            assert reader.list_stored_turn_perspectives(GAME_ID, turn_number) == [PERSPECTIVE]
        with pytest.raises(ValidationError, match="Stored game info"):
            reader.is_stored(GAME_ID, PERSPECTIVE, N)

    def test_undecodable_info_of_game_without_accelerated_start_answers_everything(
        self, turn_info_cache
    ) -> None:
        backend = CountingBackend()
        backend.put(INFO_KEY, _info(is_closed=True, accelerated_turns=0))
        backend.put(
            turn_store_key(GAME_ID, PERSPECTIVE, 2), _turn(2, game_turn=2, accelerated_turns=0)
        )
        _undecodable_info(backend)
        reader = _reader(backend, turn_info_cache)

        assert reader.is_stored(GAME_ID, PERSPECTIVE, 2) is True
        assert reader.list_stored_turn_numbers(GAME_ID, PERSPECTIVE) == [2]
        assert reader.list_stored_turn_perspectives(GAME_ID, 2) == [PERSPECTIVE]


class TestRecordTurnWrite:
    def test_pre_host_document_is_not_cached(self, turn_info_cache) -> None:
        backend = _accelerated_game(is_closed=False)
        reader = _reader(backend, turn_info_cache)

        reader.record_turn_write(
            GAME_ID, PERSPECTIVE, N, turn_info_from_json(_turn(N, game_turn=1))
        )

        assert turn_info_cache.peek(GAME_ID, PERSPECTIVE, N) is None

    def test_host_processed_document_is_cached(self, turn_info_cache) -> None:
        backend = _accelerated_game(is_closed=True)
        written = turn_info_from_json(_turn(N, game_turn=N))
        backend.put(turn_store_key(GAME_ID, PERSPECTIVE, N), _turn(N, game_turn=N))
        reader = _reader(backend, turn_info_cache)

        reader.record_turn_write(GAME_ID, PERSPECTIVE, N, written)

        assert reader.get_turn_info(GAME_ID, PERSPECTIVE, N) is written

    def test_drops_the_header_of_the_replaced_document(self, turn_info_cache) -> None:
        backend = _accelerated_game(is_closed=True)
        reader = _reader(backend, turn_info_cache)
        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is False

        backend.put(turn_store_key(GAME_ID, PERSPECTIVE, N), _turn(N, game_turn=N))
        reader.record_turn_write(
            GAME_ID, PERSPECTIVE, N, turn_info_from_json(_turn(N, game_turn=N))
        )

        assert reader.is_stored(GAME_ID, PERSPECTIVE, N) is True
