"""Evidence losses are counted per key, and a watch sees the ones after it started."""

from __future__ import annotations

import threading
from collections.abc import Callable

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


class _KeyThatActsBeforeItsCountIsStored(tuple):
    """An evidence key that runs ``act`` between the read and the write of a record.

    A record looks its key up twice, first to read the count and then to store
    it, and each lookup hashes the key. The second hash runs ``act``.
    """

    act: Callable[[], None]
    hash_count = 0

    def __hash__(self) -> int:
        self.hash_count += 1
        if self.hash_count == 2:
            self.act()
        return super().__hash__()


def test_concurrent_records_lose_none():
    """A second record that starts inside the first one's read and write still counts."""
    losses = EvidenceLosses()
    other_record = threading.Thread(target=losses.record, args=((1, 8),), daemon=True)

    def record_on_another_thread() -> None:
        other_record.start()
        # Ends here only if nothing keeps the other record out of this one.
        other_record.join(timeout=0.2)

    key = _KeyThatActsBeforeItsCountIsStored((1, 8))
    key.act = record_on_another_thread

    losses.record(key)
    other_record.join(timeout=10)

    assert not other_record.is_alive()
    assert losses.counts(((1, 8),)) == (2,)
