"""Evidence losses are counted per key, and a watch sees the ones after it started."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from api.evidence_losses import EMPTY_EVIDENCE_WATCH, EvidenceLosses


def test_a_watch_sees_only_a_loss_of_its_own_keys_after_it_started():
    losses = EvidenceLosses()
    losses.record((1, 8))
    watch = losses.watch((1, 8), (1, 9))
    assert not watch.has_losses

    losses.record((1, 7))
    assert not watch.has_losses

    losses.record((1, 9))
    assert watch.has_losses
    assert not losses.watch((1, 8), (1, 9)).has_losses


def test_an_empty_watch_never_has_losses():
    losses = EvidenceLosses()
    watch = losses.watch()
    losses.record((1, 8))

    assert not watch.has_losses
    assert not EMPTY_EVIDENCE_WATCH.has_losses


def test_concurrent_records_lose_none():
    losses = EvidenceLosses()
    threads, records_per_thread = 8, 2000

    def record_many(_thread: int) -> None:
        for _ in range(records_per_thread):
            losses.record((1, 8))

    with ThreadPoolExecutor(threads) as pool:
        list(pool.map(record_many, range(threads)))

    assert losses.counts(((1, 8),)) == (threads * records_per_thread,)
