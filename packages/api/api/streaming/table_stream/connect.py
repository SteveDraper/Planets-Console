"""The connect policy a table stream supplies, and its admission attempt and dispatch types."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar

if TYPE_CHECKING:
    from api.compute.orchestrator import ComputeOrchestrator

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
class AdmissionSubmit:
    """A registered run's id, its orchestrator accept, and the orchestrator it submits on.

    Scheduling returns it with the registration; it is never stored on the
    scheduled row. ``accept`` submits the run only while the run is still in
    its scheduler's run map, so an accept that runs after a cancel, detach or
    stream end submits nothing. ``run_id`` is the run a failed accept releases.
    """

    run_id: str
    accept: Callable[[], None]
    orchestrator: ComputeOrchestrator


@dataclass(frozen=True)
class AdmissionDispatch(Generic[ScheduledT]):
    """One player's admission result: wire to show, and the row it scheduled, if any.

    ``schedule_failed`` means only that this stream lost its scope while
    scheduling: the stream is ending, so no row is installed or closed for it.
    """

    wire_events: tuple[dict[str, object], ...] = ()
    scheduled: ScheduledT | None = None
    schedule_failed: bool = False
    # Run through ``run_admission_submit`` after this player's paint is yielded;
    # connect runs it after every player's paint. It submits on the caller, or on
    # the background lane when its chain fill must fetch turns. None when nothing
    # is submitted: a cached-complete admission, or a submit-deferred registration.
    admission_submit: AdmissionSubmit | None = None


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

    def run_admission_submit(
        self,
        attempt: AdmissionAttempt,
        dispatch: AdmissionDispatch[ScheduledT],
    ) -> None:
        """Run ``dispatch``'s admission submit, if it has one, for ``attempt``'s row."""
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
