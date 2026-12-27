"""Counts of the saved evidence that was lost, and watches on those counts.

An evidence loss is a change to saved evidence that can stop a scope from being
satisfied: a deleted file, state rewritten in place, or a mark that asks for
more. The persistence service that makes such a change records it here, right
after the change. Whoever relies on evidence read earlier starts a watch before
the read and asks it later, from memory, whether any of that evidence was lost
since.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

type EvidenceKey = tuple[int, ...]
"""Names one piece of evidence. The service that owns the losses defines the parts."""


class EvidenceLosses:
    """How often each key's evidence was lost in this process.

    A key has an entry only once it had a loss. The lock is held for the count
    alone, so callers may record and compare while they hold other locks.
    """

    def __init__(self) -> None:
        self._counts: dict[EvidenceKey, int] = {}
        self._lock = threading.Lock()

    def record(self, key: EvidenceKey) -> None:
        """Count one loss of ``key``'s evidence. Call it after the change is made."""
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + 1

    def counts(self, keys: tuple[EvidenceKey, ...]) -> tuple[int, ...]:
        """The losses so far of each key, read together."""
        with self._lock:
            return tuple(self._counts.get(key, 0) for key in keys)

    def watch(self, *keys: EvidenceKey) -> EvidenceWatch:
        """Watch ``keys`` from now on. Start it before reading their evidence."""
        return EvidenceWatch(losses=self, keys=keys, counts_at_start=self.counts(keys))


@dataclass(frozen=True)
class EvidenceWatch:
    """Whether any watched key had a loss since the watch started."""

    losses: EvidenceLosses
    keys: tuple[EvidenceKey, ...]
    counts_at_start: tuple[int, ...]

    @property
    def has_losses(self) -> bool:
        return self.losses.counts(self.keys) != self.counts_at_start


EMPTY_EVIDENCE_WATCH = EvidenceLosses().watch()
"""A watch on nothing, which never has losses."""
