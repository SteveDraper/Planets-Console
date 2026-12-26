"""Tell listeners when a player's fleet ledger write starts and ends."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass


@dataclass(frozen=True)
class FleetLedgerWriteNotice:
    """One player's ledger write attempt has started.

    The listener returns the callable that runs when that attempt ends.
    """

    game_id: int
    perspective: int
    turn: int
    player_id: int


FleetLedgerWriteEnd = Callable[[], None]
FleetLedgerWriteListener = Callable[[FleetLedgerWriteNotice], FleetLedgerWriteEnd]

_ledger_write_listeners: list[FleetLedgerWriteListener] = []
_ledger_write_listeners_lock = threading.Lock()


def register_fleet_ledger_write_listener(
    listener: FleetLedgerWriteListener,
) -> Callable[[], None]:
    """Subscribe to ledger write attempts. The returned callable unregisters.

    An attempt calls ``listener`` with the player turn, then calls the callable
    ``listener`` returned when the attempt ends.
    """
    with _ledger_write_listeners_lock:
        _ledger_write_listeners.append(listener)

    def unregister() -> None:
        with _ledger_write_listeners_lock:
            try:
                _ledger_write_listeners.remove(listener)
            except ValueError:
                return

    return unregister


@contextmanager
def fleet_ledger_write(
    game_id: int,
    perspective: int,
    turn: int,
    player_id: int,
) -> Iterator[None]:
    """Bracket one ledger write attempt for the listeners registered now."""
    with _ledger_write_listeners_lock:
        listeners = tuple(_ledger_write_listeners)
    notice = FleetLedgerWriteNotice(
        game_id=game_id,
        perspective=perspective,
        turn=turn,
        player_id=player_id,
    )
    ends: list[FleetLedgerWriteEnd] = []
    try:
        for listener in listeners:
            ends.append(listener(notice))
        yield
    finally:
        for end in reversed(ends):
            end()
