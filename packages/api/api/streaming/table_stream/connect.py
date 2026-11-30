"""The connect policy a table stream supplies, and its admission attempt and dispatch types."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar

ScheduledT = TypeVar("ScheduledT")
AdmissionT = TypeVar("AdmissionT")
EventT = TypeVar("EventT")


@dataclass(frozen=True)
class AdmissionAttempt:
    """One admission of one player's row: the player and its per-stream attempt number.

    Starting an attempt makes every earlier attempt for the player stale. Only
    the latest attempt installs its row or closes it on failure.
    """

    player_id: int
    number: int


@dataclass(frozen=True)
class AdmissionDispatch(Generic[ScheduledT]):
    """One player's admission result: wire to show, and the row it scheduled, if any.

    ``schedule_failed`` means only that this stream lost its scope while
    scheduling: the stream is ending, so no row is installed or closed for it.
    """

    wire_events: tuple[dict[str, object], ...] = ()
    scheduled: ScheduledT | None = None
    schedule_failed: bool = False
    # Runs after this player's paint is yielded, and after every player's paint
    # when connect defers it. Orchestrator accept can block on a missing turn.
    defer_submit: Callable[[], None] | None = None


class TableStreamConnectPolicy(Protocol[ScheduledT, AdmissionT, EventT]):
    def preamble_events(self) -> tuple[dict[str, object], ...]: ...

    def attach(self) -> None: ...

    def detach(self) -> None: ...

    def owns_table_stream(self) -> bool: ...

    def resolve_admission(self, player_id: int) -> AdmissionT: ...

    def dispatch_admission(
        self,
        player_id: int,
        admission: AdmissionT,
    ) -> AdmissionDispatch[ScheduledT]: ...

    def current_scheduled_rows(self) -> tuple[ScheduledT, ...]: ...

    def begin_connect_attempt(self, player_id: int) -> AdmissionAttempt | None:
        """Start connect's attempt for the player; None when an attempt already started.

        A reschedule that reached the player first owns its row, so connect
        skips the player.
        """
        ...

    def install_connect_dispatch(
        self,
        attempt: AdmissionAttempt,
        dispatch: AdmissionDispatch[ScheduledT],
    ) -> bool:
        """Install the row only while ``attempt`` is the player's latest; return whether it did.

        A stale attempt releases the run it dispatched. Connect yields the
        wires and holds the submit itself.
        """
        ...

    def drain_pending_wire_events(self) -> list[dict[str, object]]: ...

    def wake_multiplex(self) -> threading.Event: ...

    def multiplex_event_to_wire_events(
        self,
        row: ScheduledT,
        raw_event: EventT,
    ) -> Iterator[dict[str, object]]: ...

    def tag_event(self, event: dict[str, object], player_id: int) -> dict[str, object]: ...

    def terminal_types(self) -> frozenset[str]: ...
