"""Read-through LRU for decoded ``TurnInfo``, keyed by ``(game_id, perspective, turn)``.

``build_service_stack`` builds one per service stack and hands it to the
stack's ``StoredTurnInfoReader``, which holds the only handle: every install
is a fill of the reader's own decode through :meth:`TurnInfoCache.get_or_fill`,
and turn and game-info writes drop entries. This is not a ``StorageBackend``
document cache.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from api.lru_cache import ReadThroughLruCache
from api.models.game import TurnInfo

_DEFAULT_MAXSIZE = 128

TurnCacheKey = tuple[int, int, int]  # (game_id, perspective, turn)


@dataclass
class TurnInfoCache:
    """Read-through LRU for ``TurnInfo``, keyed by shell + turn.

    A fill that overlaps a write (``put``, ``drop`` or ``drop_game``) is returned
    but not cached.
    """

    maxsize: int = _DEFAULT_MAXSIZE
    _cache: ReadThroughLruCache[TurnCacheKey, TurnInfo] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._cache = ReadThroughLruCache(self.maxsize)

    @property
    def underlying_load_calls(self) -> int:
        """Number of misses that reached a fill function (tests/diagnostics)."""
        return self._cache.load_calls

    def get_or_fill(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        fill: Callable[[], TurnInfo],
    ) -> TurnInfo:
        """The cached turn, or ``fill()``'s, cached unless a write overlapped the fill.

        Only ``StoredTurnInfoReader`` calls this, with a decode of the stored document.
        """
        return self._cache.get_or_load((game_id, perspective, turn_number), fill)

    def peek(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo | None:
        """The cached turn, or None on a miss; a miss fills nothing."""
        return self._cache.peek((game_id, perspective, turn_number))

    def put(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        turn: TurnInfo,
    ) -> None:
        """Insert or replace a cached turn after that turn document is written."""
        self._cache.put((game_id, perspective, turn_number), turn)

    def drop(self, game_id: int, perspective: int, turn_number: int) -> None:
        """Forget a cached turn after that turn document is written without a TurnInfo."""
        self._cache.drop((game_id, perspective, turn_number))

    def drop_game(self, game_id: int) -> None:
        """Forget every cached turn of one game after a write its decodes depend on."""
        self._cache.drop_where(lambda key: key[0] == game_id)
