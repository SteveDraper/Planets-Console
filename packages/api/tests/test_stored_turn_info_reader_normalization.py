"""The stored-turn reader normalizes every decode, and a turn write only drops.

Game 691384 turn 4 omits its scoreboard change columns and normalizes against
turn 3, read raw from storage.
"""

from __future__ import annotations

import threading

import pytest
from api.compute.turn_cache import TurnInfoCache
from api.errors import NotFoundError, ValidationError
from api.models.game import TurnInfo
from api.models.player import ScoreChangeSource
from api.services.credential_service import CredentialService
from api.services.game_service import GameService
from api.services.stored_turn_info_reader import StoredTurnInfoReader, turn_store_key
from api.services.turn_load_service import TurnLoadService
from api.storage.memory_asset import MemoryAssetBackend

from tests.scoreboard_691384_fixtures import (
    GAME_ID,
    OMITTING_TURN,
    PERSPECTIVE,
    PRIOR_TURN,
    store_turn_691384,
    turn_document_691384,
)

PRIOR_KEY = turn_store_key(GAME_ID, PERSPECTIVE, PRIOR_TURN)


def _storage(*turn_numbers: int) -> MemoryAssetBackend:
    storage = MemoryAssetBackend(initial={})
    for turn_number in turn_numbers:
        store_turn_691384(storage, turn_number)
    return storage


def _sources(turn: TurnInfo) -> dict[int, ScoreChangeSource]:
    return {score.ownerid: score.change_source for score in turn.scores}


def _turn_loader(storage, reader: StoredTurnInfoReader) -> TurnLoadService:
    credentials = CredentialService(storage)
    return TurnLoadService(
        storage, credentials, GameService(storage, credentials), stored_turns=reader
    )


def _store(turns: TurnLoadService, turn_number: int) -> None:
    document = turn_document_691384(turn_number)
    turns._store_turn_rst(
        GAME_ID,
        PERSPECTIVE,
        turn_number,
        document,
        turn=turns.deserialize_archive_turn_rst(GAME_ID, document),
    )


def _assert_normalized_against_turn_3(turn: TurnInfo) -> None:
    sources = _sources(turn)
    assert sources.pop(4) is ScoreChangeSource.JOINED
    assert set(sources.values()) == {ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF}


def _assert_every_row_unknown(turn: TurnInfo) -> None:
    assert set(_sources(turn).values()) == {ScoreChangeSource.UNKNOWN}


@pytest.mark.parametrize("cache", [TurnInfoCache(), None], ids=["cached", "uncached"])
def test_decode_normalizes_against_the_stored_prior(cache) -> None:
    reader = StoredTurnInfoReader(_storage(PRIOR_TURN, OMITTING_TURN), cache)

    _assert_normalized_against_turn_3(reader.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN))


def test_the_prior_is_read_raw_and_never_installed() -> None:
    cache = TurnInfoCache()
    reader = StoredTurnInfoReader(_storage(PRIOR_TURN, OMITTING_TURN), cache)

    reader.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN)

    assert cache.peek(GAME_ID, PERSPECTIVE, PRIOR_TURN) is None
    assert cache.peek(GAME_ID, PERSPECTIVE, OMITTING_TURN) is not None


def test_a_board_that_does_not_depend_on_its_prior_is_returned_as_stored() -> None:
    reader = StoredTurnInfoReader(_storage(PRIOR_TURN))

    turn_three = reader.get_turn_info(GAME_ID, PERSPECTIVE, PRIOR_TURN)

    assert set(_sources(turn_three).values()) == {ScoreChangeSource.REPORTED}


def test_missing_prior_marks_every_row_unknown() -> None:
    reader = StoredTurnInfoReader(_storage(OMITTING_TURN), TurnInfoCache())

    _assert_every_row_unknown(reader.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN))


def test_a_prior_that_does_not_decode_fails_the_read_loudly() -> None:
    storage = _storage(OMITTING_TURN)
    storage.put(PRIOR_KEY, {"settings": "not a settings object"})
    reader = StoredTurnInfoReader(storage, TurnInfoCache())

    with pytest.raises(ValidationError):
        reader.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN)


def test_a_prior_that_does_not_decode_never_blocks_storing_the_turn() -> None:
    storage = MemoryAssetBackend(initial={})
    storage.put(PRIOR_KEY, {"settings": "not a settings object"})
    turns = _turn_loader(storage, StoredTurnInfoReader(storage, TurnInfoCache()))

    _store(turns, OMITTING_TURN)

    assert turns.is_turn_stored(GAME_ID, PERSPECTIVE, OMITTING_TURN)
    with pytest.raises(ValidationError):
        turns.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN)


def test_writing_a_turn_reads_it_back_normalized() -> None:
    storage = _storage(PRIOR_TURN)
    turns = _turn_loader(storage, StoredTurnInfoReader(storage, TurnInfoCache()))

    _store(turns, OMITTING_TURN)

    _assert_normalized_against_turn_3(turns.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN))


def test_a_late_prior_write_drops_the_turn_normalized_without_it() -> None:
    storage = _storage(OMITTING_TURN)
    turns = _turn_loader(storage, StoredTurnInfoReader(storage, TurnInfoCache()))
    _assert_every_row_unknown(turns.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN))

    _store(turns, PRIOR_TURN)

    _assert_normalized_against_turn_3(turns.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN))


class _PriorReadPausesAfterMissing(MemoryAssetBackend):
    """Holds the first read of the prior turn, after it misses, until released."""

    def __init__(self) -> None:
        super().__init__(initial={})
        self.prior_missed = threading.Event()
        self.release = threading.Event()
        self._paused = False

    def get(self, key: str):
        if key != PRIOR_KEY or self._paused:
            return super().get(key)
        self._paused = True
        try:
            return super().get(key)
        except NotFoundError:
            self.prior_missed.set()
            assert self.release.wait(timeout=5)
            raise


def test_a_fill_interleaved_with_a_prior_write_is_returned_but_not_cached() -> None:
    storage = _PriorReadPausesAfterMissing()
    store_turn_691384(storage, OMITTING_TURN)
    cache = TurnInfoCache()
    reader = StoredTurnInfoReader(storage, cache)
    turns = _turn_loader(storage, reader)
    filled: list[TurnInfo] = []
    filler = threading.Thread(
        target=lambda: filled.append(reader.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN))
    )

    filler.start()
    assert storage.prior_missed.wait(timeout=5)
    _store(turns, PRIOR_TURN)
    storage.release.set()
    filler.join(timeout=5)

    _assert_every_row_unknown(filled[0])
    assert cache.peek(GAME_ID, PERSPECTIVE, OMITTING_TURN) is None
    _assert_normalized_against_turn_3(reader.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN))


def test_board_depends_on_prior_reads_the_raw_board_even_when_cached_normalized() -> None:
    reader = StoredTurnInfoReader(_storage(PRIOR_TURN, OMITTING_TURN), TurnInfoCache())
    reader.get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN)

    assert reader.board_depends_on_prior(GAME_ID, PERSPECTIVE, OMITTING_TURN) is True
    assert reader.board_depends_on_prior(GAME_ID, PERSPECTIVE, PRIOR_TURN) is False
    assert reader.board_depends_on_prior(GAME_ID, PERSPECTIVE, OMITTING_TURN + 1) is False


def test_board_owner_ids_lists_every_row_owner() -> None:
    reader = StoredTurnInfoReader(_storage(PRIOR_TURN, OMITTING_TURN), TurnInfoCache())

    assert reader.board_owner_ids(GAME_ID, PERSPECTIVE, OMITTING_TURN) == frozenset(range(1, 12))
    assert reader.board_owner_ids(GAME_ID, PERSPECTIVE, PRIOR_TURN) == frozenset(
        {1, 2, 3, 5, 6, 7, 8, 9, 10, 11}
    )
    assert reader.board_owner_ids(GAME_ID, PERSPECTIVE, OMITTING_TURN + 1) == frozenset()
