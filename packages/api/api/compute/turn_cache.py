"""Process-local read-through LRU for ``TurnInfo``.

One cache per process, keyed by ``(game_id, perspective, turn)``. Scores and
storage ``TurnInfo`` loads share it. The fleet observation job does not carry
a turn. Parent orchestrator splice uses this type and key; worker heaps stay
separate. This is not a ``StorageBackend`` document cache.

Module imports stay interpreter-safe (no DAG, FastAPI, or file storage) so
interpreter workers can initialize this cache.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from api.lru_cache import ReadThroughLruCache
from api.models.game import TurnInfo

if TYPE_CHECKING:
    from api.compute.dag import PlannedComputeNode
    from api.compute.scope import ComputeScope

_DEFAULT_MAXSIZE = 128
_WORKER_MAXSIZE = 32

TurnCacheKey = tuple[int, int, int]  # (game_id, perspective, turn)
LoadTurnFn = Callable[[int], TurnInfo | None]


@dataclass
class TurnInfoCache:
    """Read-through LRU for ``TurnInfo``, keyed by shell + turn.

    Callers supply a fill ``load_turn`` on miss; hits never invoke it.
    Fill functions load a stored turn. Fleet observation legs do not fill this cache.
    A fill that overlaps a write (``put``, ``drop`` or ``drop_game``) is returned
    but not cached.
    """

    maxsize: int = _DEFAULT_MAXSIZE
    _cache: ReadThroughLruCache[TurnCacheKey, TurnInfo] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._cache = ReadThroughLruCache(self.maxsize)

    @property
    def underlying_load_calls(self) -> int:
        """Number of calls that reached a wrapped fill function (tests/diagnostics)."""
        return self._cache.load_calls

    def get(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        load_turn: LoadTurnFn,
    ) -> TurnInfo | None:
        """Read-through LRU lookup for one stored turn under a game/perspective shell."""
        return self._cache.get_or_load(
            (game_id, perspective, turn_number), lambda: load_turn(turn_number)
        )

    def peek(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo | None:
        """The cached turn, or None on a miss; a miss fills nothing."""
        return self._cache.peek((game_id, perspective, turn_number))

    def prefetch(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        load_turn: LoadTurnFn,
    ) -> TurnInfo | None:
        """Warm the cache for one turn (same semantics as :meth:`get`)."""
        return self.get(game_id, perspective, turn_number, load_turn=load_turn)

    def prefetch_planned_nodes(
        self,
        planned_nodes: Iterable[PlannedComputeNode],
        *,
        load_turn: LoadTurnFn,
        game_id: int,
        perspective: int,
    ) -> None:
        """Warm turns referenced by a planned compute DAG under one shell."""
        for planned in planned_nodes:
            self._prefetch_scope_turn(
                planned.scope,
                load_turn=load_turn,
                game_id=game_id,
                perspective=perspective,
            )
            for dependency_scope in planned.dependency_scopes:
                self._prefetch_scope_turn(
                    dependency_scope,
                    load_turn=load_turn,
                    game_id=game_id,
                    perspective=perspective,
                )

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

    def reset_fill_calls(self) -> None:
        """Reset the fill counter without dropping entries (tests/diagnostics)."""
        self._cache.reset_load_calls()

    def clear(self) -> None:
        """Drop all cached turns (tests / orchestrator shutdown)."""
        self._cache.clear()

    def _prefetch_scope_turn(
        self,
        scope: ComputeScope,
        *,
        load_turn: LoadTurnFn,
        game_id: int,
        perspective: int,
    ) -> None:
        from api.compute.scope import WILDCARD

        if scope.turn == WILDCARD or not isinstance(scope.turn, int):
            return
        shell_game_id = scope.game_id if isinstance(scope.game_id, int) else game_id
        shell_perspective = scope.perspective if isinstance(scope.perspective, int) else perspective
        self.prefetch(
            shell_game_id,
            shell_perspective,
            scope.turn,
            load_turn=load_turn,
        )


_process_cache_lock = threading.Lock()
_process_cache: TurnInfoCache | None = None


def get_process_turn_info_cache() -> TurnInfoCache:
    """Return this process's TurnInfo LRU (parent splice and worker heaps)."""
    global _process_cache
    with _process_cache_lock:
        if _process_cache is None:
            _process_cache = TurnInfoCache()
        return _process_cache


def replace_process_turn_info_cache(*, maxsize: int = _DEFAULT_MAXSIZE) -> TurnInfoCache:
    """Install a fresh process cache (worker pool initializer)."""
    global _process_cache
    with _process_cache_lock:
        _process_cache = TurnInfoCache(maxsize=maxsize)
        return _process_cache


def clear_process_turn_info_cache() -> None:
    """Drop every cached turn in this process (tests / orchestrator shutdown)."""
    get_process_turn_info_cache().clear()


def worker_turn_info_cache_maxsize() -> int:
    """LRU bound used when initializing interpreter/process fleet workers."""
    return _WORKER_MAXSIZE
