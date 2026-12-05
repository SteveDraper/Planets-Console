"""Bounded LRU caches backed by OrderedDict.

``LruCache`` is the unsynchronized map shared by the file-backend document
cache and the read-through caches. ``ReadThroughLruCache`` is the thread-safe
read-through form used by the process TurnInfo cache and the stored turn
settings cache.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Generic, TypeVar, overload

K = TypeVar("K")
V = TypeVar("V")


class LruCache(Generic[K, V]):
    """Insert-or-update with move-to-end; evict least-recently-used past maxsize."""

    def __init__(self, maxsize: int) -> None:
        self._maxsize = maxsize
        self._entries: OrderedDict[K, V] = OrderedDict()

    @property
    def maxsize(self) -> int:
        """Entry cap fixed at construction."""
        return self._maxsize

    def get(self, key: K) -> V | None:
        """Return cached value and mark key as recently used, or None if absent."""
        if key not in self._entries:
            return None
        self._entries.move_to_end(key)
        return self._entries[key]

    def put(self, key: K, value: V) -> None:
        """Insert or update and evict LRU entries when over capacity."""
        self._entries[key] = value
        self._entries.move_to_end(key)
        while len(self._entries) > self._maxsize:
            self._entries.popitem(last=False)

    def drop(self, key: K) -> None:
        """Remove ``key`` if present; missing keys are a no-op."""
        self._entries.pop(key, None)

    def drop_where(self, matches: Callable[[K], bool]) -> None:
        """Remove every entry whose key ``matches``."""
        for key in [key for key in self._entries if matches(key)]:
            del self._entries[key]

    def clear(self) -> None:
        self._entries.clear()

    def __contains__(self, key: object) -> bool:
        return key in self._entries

    def __len__(self) -> int:
        return len(self._entries)


class ReadThroughLruCache(Generic[K, V]):
    """Thread-safe read-through LRU whose fills never outlive a concurrent write.

    Every ``put``, ``drop``, ``drop_where`` and ``clear`` advances a write epoch. A miss
    records the epoch, then loads without holding the lock. The loaded value is
    installed only when no write landed meanwhile, so a load of a value a write
    replaced or dropped is returned to its caller but never cached. The epoch is
    cache-wide: a write to any key withholds every fill in flight. A load that
    returns None is never cached.
    """

    def __init__(self, maxsize: int) -> None:
        self._entries: LruCache[K, V] = LruCache(maxsize)
        self._lock = threading.Lock()
        self._write_epoch = 0
        self._load_calls = 0

    @property
    def load_calls(self) -> int:
        """Number of misses that reached a load function (tests/diagnostics)."""
        return self._load_calls

    @overload
    def get_or_load(self, key: K, load: Callable[[], V]) -> V: ...

    @overload
    def get_or_load(self, key: K, load: Callable[[], V | None]) -> V | None: ...

    def get_or_load(self, key: K, load: Callable[[], V | None]) -> V | None:
        """Return the cached value, or load it and cache it unless a write overlapped."""
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                return cached
            epoch_before_load = self._write_epoch
            self._load_calls += 1
        loaded = load()
        if loaded is None:
            return None
        with self._lock:
            existing = self._entries.get(key)
            if existing is not None:
                return existing
            if self._write_epoch == epoch_before_load:
                self._entries.put(key, loaded)
        return loaded

    def peek(self, key: K) -> V | None:
        """Return the cached value, or None on a miss; a miss loads nothing."""
        with self._lock:
            return self._entries.get(key)

    def put(self, key: K, value: V) -> None:
        """Insert or replace a value after the write it reflects."""
        with self._lock:
            self._write_epoch += 1
            self._entries.put(key, value)

    def drop(self, key: K) -> None:
        """Forget a value after a write that leaves no value to cache."""
        with self._lock:
            self._write_epoch += 1
            self._entries.drop(key)

    def drop_where(self, matches: Callable[[K], bool]) -> None:
        """Forget every value whose key ``matches``, after a write those values predate."""
        with self._lock:
            self._write_epoch += 1
            self._entries.drop_where(matches)

    def reset_load_calls(self) -> None:
        """Reset the load counter without dropping entries (tests/diagnostics)."""
        with self._lock:
            self._load_calls = 0

    def clear(self) -> None:
        """Drop every entry and reset the load counter."""
        with self._lock:
            self._write_epoch += 1
            self._entries.clear()
            self._load_calls = 0
