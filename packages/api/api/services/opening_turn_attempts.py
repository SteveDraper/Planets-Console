"""What this process remembers about best-effort fetches of a shell's opening turn.

A submit whose dependency closure reads turn 1 of an accelerated game makes one
best-effort fetch of that turn when it is not stored
(``fetch_opening_turn_if_required``). This record keeps that fetch from
repeating: a failed fetch is remembered per shell (game, perspective) until the
game's stored info is next written, and a fetch is marked in flight from its
start (inline) or its post (to the background lane) until it ends, so a shell
has at most one fetch at a time. A deferred submit, or a fetch whose login
cannot fetch turns, is never recorded here.

The failures are a bounded LRU, so an evicted failure only allows one more
attempt. An in-flight mark is always cleared, by the fetch that ends or by the
post that does not run, so the marks are bounded by the fetches in flight.
"""

from __future__ import annotations

import threading

from api.lru_cache import LruCache

# Failed opening-turn fetches of the shells (game, perspective) in active use.
_FAILED_SHELLS_MAXSIZE = 256

ShellKey = tuple[int, int]  # (game_id, perspective)


class OpeningTurnAttempts:
    """Failed and in-flight opening-turn fetches, per shell; thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._failed_shells: LruCache[ShellKey, bool] = LruCache(_FAILED_SHELLS_MAXSIZE)
        self._in_flight_shells: set[ShellKey] = set()

    def opening_turn_failed(self, game_id: int, perspective: int) -> bool:
        """Whether a fetch of the shell's opening turn failed since the game's info was written."""
        with self._lock:
            return self._failed_shells.get((game_id, perspective)) is not None

    def record_opening_turn_failure(self, game_id: int, perspective: int) -> None:
        """Remember that a fetch of the shell's opening turn did not store it."""
        with self._lock:
            self._failed_shells.put((game_id, perspective), True)

    def begin_fetch(self, game_id: int, perspective: int) -> bool:
        """Mark a fetch of the shell's opening turn in flight; False when one already is."""
        shell = (game_id, perspective)
        with self._lock:
            if shell in self._in_flight_shells:
                return False
            self._in_flight_shells.add(shell)
            return True

    def end_fetch(self, game_id: int, perspective: int) -> None:
        """Clear the shell's in-flight mark: its fetch ended, or its post will never run."""
        with self._lock:
            self._in_flight_shells.discard((game_id, perspective))

    def drop_game(self, game_id: int) -> None:
        """Forget the game's failed fetches after its stored info is written; marks stay."""
        with self._lock:
            self._failed_shells.drop_where(lambda shell: shell[0] == game_id)
