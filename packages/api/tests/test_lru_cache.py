"""Unit tests for the shared OrderedDict LRU."""

import threading
from collections.abc import Callable

import pytest
from api.lru_cache import LruCache, ReadThroughLruCache


def test_lru_evicts_least_recently_used() -> None:
    cache: LruCache[str, int] = LruCache(2)
    assert cache.maxsize == 2
    cache.put("a", 1)
    cache.put("b", 2)
    cache.put("c", 3)
    assert "a" not in cache
    assert cache.get("b") == 2
    assert cache.get("c") == 3
    assert len(cache) == 2


def test_lru_get_moves_key_to_recent() -> None:
    cache: LruCache[str, int] = LruCache(2)
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") == 1
    cache.put("c", 3)
    assert "b" not in cache
    assert cache.get("a") == 1
    assert cache.get("c") == 3


def test_lru_drop_and_clear() -> None:
    cache: LruCache[str, str] = LruCache(4)
    cache.put("a", "x")
    cache.drop("a")
    cache.drop("missing")
    assert cache.get("a") is None
    cache.put("b", "y")
    cache.clear()
    assert len(cache) == 0
    assert "b" not in cache


def _load_overlapping(
    cache: ReadThroughLruCache[str, str], write: Callable[[], None]
) -> str | None:
    """Fill key "a" with "stale" while ``write`` runs between the miss and the install."""
    load_started = threading.Event()
    write_done = threading.Event()
    filled: list[str | None] = []

    def stale_load() -> str:
        load_started.set()
        assert write_done.wait(timeout=5)
        return "stale"

    filler = threading.Thread(target=lambda: filled.append(cache.get_or_load("a", stale_load)))
    filler.start()
    assert load_started.wait(timeout=5)
    write()
    write_done.set()
    filler.join(timeout=5)
    return filled[0]


def test_lru_drop_where_removes_matching_keys() -> None:
    cache: LruCache[tuple[int, int], str] = LruCache(4)
    cache.put((1, 1), "a")
    cache.put((1, 2), "b")
    cache.put((2, 1), "c")
    cache.drop_where(lambda key: key[0] == 1)
    assert len(cache) == 1
    assert cache.get((2, 1)) == "c"


def test_read_through_hit_skips_load() -> None:
    cache: ReadThroughLruCache[str, str] = ReadThroughLruCache(4)
    assert cache.get_or_load("a", lambda: "x") == "x"
    assert cache.get_or_load("a", lambda: "y") == "x"
    assert cache.load_calls == 1


def test_read_through_none_is_not_cached() -> None:
    cache: ReadThroughLruCache[str, str] = ReadThroughLruCache(4)
    assert cache.get_or_load("a", lambda: None) is None
    assert cache.get_or_load("a", lambda: "x") == "x"
    assert cache.load_calls == 2


@pytest.mark.parametrize("write_key", ["a", "other"])
def test_read_through_fill_overlapping_drop_is_returned_not_cached(write_key: str) -> None:
    cache: ReadThroughLruCache[str, str] = ReadThroughLruCache(4)

    assert _load_overlapping(cache, lambda: cache.drop(write_key)) == "stale"
    assert cache.get_or_load("a", lambda: "fresh") == "fresh"


@pytest.mark.parametrize("dropped_key", ["a", "other"])
def test_read_through_fill_overlapping_drop_where_is_not_cached(dropped_key: str) -> None:
    cache: ReadThroughLruCache[str, str] = ReadThroughLruCache(4)

    assert _load_overlapping(cache, lambda: cache.drop_where(lambda key: key == dropped_key)) == (
        "stale"
    )
    assert cache.get_or_load("a", lambda: "fresh") == "fresh"


def test_read_through_fill_overlapping_put_returns_written_value() -> None:
    cache: ReadThroughLruCache[str, str] = ReadThroughLruCache(4)

    assert _load_overlapping(cache, lambda: cache.put("a", "written")) == "written"
    assert cache.get_or_load("a", lambda: "fresh") == "written"


def test_read_through_fill_overlapping_clear_is_not_cached() -> None:
    cache: ReadThroughLruCache[str, str] = ReadThroughLruCache(4)

    assert _load_overlapping(cache, cache.clear) == "stale"
    assert cache.get_or_load("a", lambda: "fresh") == "fresh"
    assert cache.load_calls == 1
