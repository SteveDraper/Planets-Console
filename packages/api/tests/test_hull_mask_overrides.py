"""Tests for the hull catalog mask override store."""

from __future__ import annotations

import threading

import pytest
from api.analytics.scores.hull_mask_overrides import (
    HullMaskOverrides,
    HullMaskSnapshot,
)
from api.errors import NotFoundError
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSuperseded, ScoresRowLocation
from api.storage.base import StorageBackend
from api.storage.memory_asset import MemoryAssetBackend

from tests.scores_exports_helpers import cached_inference_row

GAME_ID = 628580
PLAYER_ID = 5
OTHER_PLAYER_ID = 6


class _CountingBackend(MemoryAssetBackend):
    """Memory backend that counts reads and can block a write until released."""

    def __init__(self) -> None:
        super().__init__(initial={})
        self.get_calls = 0
        self.get_started = threading.Event()
        self.release_get = threading.Event()
        self.release_get.set()
        self.put_started = threading.Event()
        self.release_put = threading.Event()
        self.release_put.set()

    def get(self, key: str):
        self.get_calls += 1
        self.get_started.set()
        assert self.release_get.wait(timeout=5)
        return super().get(key)

    def put(self, key: str, value) -> None:
        self.put_started.set()
        assert self.release_put.wait(timeout=5)
        super().put(key, value)


class _RecordingSweep:
    """A row sweep that records its calls and returns a fixed result."""

    def __init__(self, deleted: RowsSuperseded | None = None) -> None:
        self.deleted = deleted or RowsSuperseded.empty(GAME_ID)
        self.calls: list[tuple[int, int]] = []
        self.on_sweep = lambda: None

    def delete_player_rows(self, game_id: int, player_id: int) -> RowsSuperseded:
        self.calls.append((game_id, player_id))
        self.on_sweep()
        return self.deleted


def _player_rows(*rows: tuple[int, int]) -> RowsSuperseded:
    """The report naming PLAYER_ID's row at each (perspective, host turn)."""
    return RowsSuperseded.from_listing(
        GAME_ID, (ScoresRowLocation(perspective, turn, PLAYER_ID) for perspective, turn in rows)
    )


def _overrides(storage: StorageBackend) -> HullMaskOverrides:
    return HullMaskOverrides(storage, stored_rows=_RecordingSweep())


def test_revision_of_an_unknown_key_is_zero_and_reads_no_storage():
    backend = _CountingBackend()
    store = _overrides(backend)

    assert store.revision(GAME_ID, PLAYER_ID) == 0
    assert backend.get_calls == 0


def test_snapshot_loads_the_override_once_and_pairs_it_with_the_revision():
    backend = _CountingBackend()
    store = _overrides(backend)

    first = store.snapshot(GAME_ID, PLAYER_ID)
    second = store.snapshot(GAME_ID, PLAYER_ID)

    assert first == HullMaskSnapshot(revision=0, user_override=None)
    assert second == first
    assert backend.get_calls == 1


def test_change_writes_storage_updates_the_cache_and_increments_the_revision():
    backend = MemoryAssetBackend(initial={})
    store = _overrides(backend)

    store.change(GAME_ID, PLAYER_ID, frozenset({3, 1}))

    assert store.revision(GAME_ID, PLAYER_ID) == 1
    assert store.snapshot(GAME_ID, PLAYER_ID) == HullMaskSnapshot(
        revision=1, user_override=frozenset({1, 3})
    )
    assert _overrides(backend).snapshot(GAME_ID, PLAYER_ID).user_override == frozenset({1, 3})
    assert store.revision(GAME_ID, OTHER_PLAYER_ID) == 0


def test_change_to_none_deletes_the_file_and_increments_the_revision():
    backend = MemoryAssetBackend(initial={})
    store = _overrides(backend)
    store.change(GAME_ID, PLAYER_ID, frozenset({1}))

    store.change(GAME_ID, PLAYER_ID, None)

    assert store.snapshot(GAME_ID, PLAYER_ID) == HullMaskSnapshot(revision=2, user_override=None)
    with pytest.raises(NotFoundError):
        backend.get(store.mask_store_key(GAME_ID, PLAYER_ID))


def test_reset_with_no_stored_override_still_increments_the_revision():
    store = _overrides(MemoryAssetBackend(initial={}))

    store.change(GAME_ID, PLAYER_ID, None)

    assert store.revision(GAME_ID, PLAYER_ID) == 1


def test_hold_and_change_on_the_same_key_serialise():
    store = _overrides(MemoryAssetBackend(initial={}))
    changed = threading.Event()

    def change() -> None:
        store.change(GAME_ID, PLAYER_ID, frozenset({1}))
        changed.set()

    with store.hold(GAME_ID, PLAYER_ID):
        worker = threading.Thread(target=change)
        worker.start()
        assert not changed.wait(timeout=0.2)
        assert store.revision(GAME_ID, PLAYER_ID) == 0
    worker.join(timeout=5)
    assert changed.is_set()
    assert store.revision(GAME_ID, PLAYER_ID) == 1


def test_a_hold_on_one_key_does_not_block_another_key():
    store = _overrides(MemoryAssetBackend(initial={}))
    changed = threading.Event()

    def change_other_player() -> None:
        store.change(GAME_ID, OTHER_PLAYER_ID, frozenset({1}))
        changed.set()

    with store.hold(GAME_ID, PLAYER_ID):
        worker = threading.Thread(target=change_other_player)
        worker.start()
        assert changed.wait(timeout=5)
    worker.join(timeout=5)


def test_revision_reads_do_not_wait_on_a_change_in_progress():
    backend = _CountingBackend()
    store = _overrides(backend)
    backend.release_put.clear()
    worker = threading.Thread(target=store.change, args=(GAME_ID, PLAYER_ID, frozenset({1})))
    worker.start()
    assert backend.put_started.wait(timeout=5)

    assert store.revision(GAME_ID, PLAYER_ID) == 0

    backend.release_put.set()
    worker.join(timeout=5)
    assert store.revision(GAME_ID, PLAYER_ID) == 1


def _snapshot_in_another_thread(store: HullMaskOverrides) -> HullMaskSnapshot:
    snapshots: list[HullMaskSnapshot] = []
    worker = threading.Thread(target=lambda: snapshots.append(store.snapshot(GAME_ID, PLAYER_ID)))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "snapshot() waited on the key lock"
    return snapshots[0]


def test_a_first_snapshot_does_not_wait_on_a_held_key_lock():
    store = _overrides(MemoryAssetBackend(initial={}))

    with store.hold(GAME_ID, PLAYER_ID):
        snapshot = _snapshot_in_another_thread(store)

    assert snapshot == HullMaskSnapshot(revision=0, user_override=None)


def test_a_later_snapshot_does_not_wait_on_a_held_key_lock():
    store = _overrides(MemoryAssetBackend(initial={}))
    store.change(GAME_ID, PLAYER_ID, frozenset({2}))

    with store.hold(GAME_ID, PLAYER_ID):
        snapshot = _snapshot_in_another_thread(store)

    assert snapshot == HullMaskSnapshot(revision=1, user_override=frozenset({2}))


def test_a_first_load_has_revision_zero_and_the_stored_override():
    backend = MemoryAssetBackend(initial={})
    _overrides(backend).change(GAME_ID, PLAYER_ID, frozenset({4, 7}))

    store = _overrides(backend)

    assert store.snapshot(GAME_ID, PLAYER_ID) == HullMaskSnapshot(
        revision=0, user_override=frozenset({4, 7})
    )


def test_revision_never_loads_a_stored_override():
    backend = _CountingBackend()
    _overrides(backend).change(GAME_ID, PLAYER_ID, frozenset({1}))
    store = _overrides(backend)

    assert store.revision(GAME_ID, PLAYER_ID) == 0
    assert backend.get_calls == 0


def test_a_first_load_published_after_a_change_returns_the_change_snapshot():
    backend = _CountingBackend()
    store = _overrides(backend)
    backend.release_get.clear()
    snapshots: list[HullMaskSnapshot] = []
    reader = threading.Thread(target=lambda: snapshots.append(store.snapshot(GAME_ID, PLAYER_ID)))
    reader.start()
    assert backend.get_started.wait(timeout=5)

    store.change(GAME_ID, PLAYER_ID, frozenset({9}))
    backend.release_get.set()
    reader.join(timeout=5)

    changed = HullMaskSnapshot(revision=1, user_override=frozenset({9}))
    assert snapshots == [changed]
    assert store.snapshot(GAME_ID, PLAYER_ID) == changed
    assert store.revision(GAME_ID, PLAYER_ID) == 1


class _FailingPutBackend(MemoryAssetBackend):
    """Memory backend whose writes fail."""

    def put(self, key: str, value) -> None:
        raise OSError("disk full")


def test_the_row_sweep_runs_inside_the_hold_before_the_mask_write():
    backend = _CountingBackend()
    sweep = _RecordingSweep()
    store = HullMaskOverrides(backend, stored_rows=sweep)
    held = threading.Event()
    # (another thread got the key hold, the mask write had started, the revision) in the sweep.
    seen_in_sweep: list[tuple[bool, bool, int]] = []

    def hold() -> None:
        with store.hold(GAME_ID, PLAYER_ID):
            held.set()

    holder = threading.Thread(target=hold)

    def record() -> None:
        holder.start()
        seen_in_sweep.append(
            (
                held.wait(timeout=0.2),
                backend.put_started.is_set(),
                store.revision(GAME_ID, PLAYER_ID),
            )
        )

    sweep.on_sweep = record

    store.change(GAME_ID, PLAYER_ID, frozenset({1}))
    holder.join(timeout=5)

    assert sweep.calls == [(GAME_ID, PLAYER_ID)]
    assert seen_in_sweep == [(False, False, 0)]
    assert held.is_set()
    assert backend.put_started.is_set()


def test_change_returns_the_sweep_result():
    deleted = _player_rows((1, 3), (1, 4), (2, 4))
    store = HullMaskOverrides(MemoryAssetBackend(initial={}), stored_rows=_RecordingSweep(deleted))

    assert store.change(GAME_ID, PLAYER_ID, frozenset({1})) == deleted
    assert store.change(GAME_ID, PLAYER_ID, None) == deleted


def test_a_failing_mask_write_leaves_rows_deleted_and_nothing_published():
    backend = _FailingPutBackend(initial={})
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    rows.put_row_without_notify(GAME_ID, 1, 3, PLAYER_ID, cached_inference_row("old mask"))
    store = HullMaskOverrides(backend, stored_rows=rows)

    with pytest.raises(OSError, match="disk full"):
        store.change(GAME_ID, PLAYER_ID, frozenset({1}))

    assert rows.get_row(GAME_ID, 1, 3, PLAYER_ID) is None
    assert store.revision(GAME_ID, PLAYER_ID) == 0
    assert store.snapshot(GAME_ID, PLAYER_ID) == HullMaskSnapshot(revision=0, user_override=None)


def test_a_change_sweeps_the_players_rows_at_every_turn_and_perspective():
    backend = MemoryAssetBackend(initial={})
    rows = InferenceRowPersistenceService(backend)
    for perspective, host_turn, player_id in (
        (1, 3, PLAYER_ID),
        (1, 7, PLAYER_ID),
        (2, 5, PLAYER_ID),
        (1, 3, OTHER_PLAYER_ID),
    ):
        rows.put_row_without_notify(
            GAME_ID, perspective, host_turn, player_id, cached_inference_row()
        )
    store = HullMaskOverrides(backend, stored_rows=rows)

    deleted = store.change(GAME_ID, PLAYER_ID, frozenset({1}))

    assert deleted == _player_rows((1, 3), (1, 7), (2, 5))
    assert rows.get_row(GAME_ID, 1, 3, PLAYER_ID) is None
    assert rows.get_row(GAME_ID, 1, 7, PLAYER_ID) is None
    assert rows.get_row(GAME_ID, 2, 5, PLAYER_ID) is None
    assert rows.get_row(GAME_ID, 1, 3, OTHER_PLAYER_ID) is not None
    assert store.snapshot(GAME_ID, PLAYER_ID).user_override == frozenset({1})
