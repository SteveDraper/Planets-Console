"""Generic round-robin multiplex drain for per-row table-stream event queues.

Both loops read a row through :func:`_yield_row_event`, which keeps two rules:

- A run's paint precedes its results. A re-admit puts its paint on pending wire
  before it submits its run, so pending wire is yielded after an event is taken
  from a row's queue and before that event is delivered.
- Nothing is delivered for a run after its terminal, once its cancel token is
  set, or once a newer run has replaced it on the row. Any items left on its
  queue stay unread. An event taken before the cancel may still be delivered.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Generator, Iterator
from typing import Protocol, TypeVar

from api.streaming.table_stream import stream_drain

_DEFAULT_MULTIPLEX_WAIT_SECONDS = 0.05


EventT = TypeVar("EventT")


class CancelToken(Protocol):
    def is_cancelled(self) -> bool: ...


class MultiplexSession(Protocol[EventT]):
    run_id: str
    event_queue: queue.Queue[EventT]
    cancel_token: CancelToken


class ScheduledStreamRow(Protocol[EventT]):
    player_id: int
    session: MultiplexSession[EventT]


def _observe_finished(session: MultiplexSession[EventT]) -> bool:
    """Seal the run's drain if its cancel token is set; return whether the drain is closed.

    A drain that is already closed is left as it is, so a run that ended on its
    terminal is not marked cancelled.
    """
    if stream_drain.is_closed(session.run_id):
        return True
    if not session.cancel_token.is_cancelled():
        return False
    stream_drain.seal_canceled(session.run_id)
    return True


def _close_pending_terminal_run(
    event: dict[str, object],
    *,
    active_rows: Callable[[], tuple[ScheduledStreamRow[EventT], ...]],
    pending_run_ids: set[str],
) -> None:
    """Finish the row run that emitted a pending terminal before its queue is read.

    Only the run named by ``runId`` is closed. A newer run for the same player stays
    open, and a terminal without ``runId`` closes nothing.
    """
    run_id = event.get("runId")
    if not isinstance(run_id, str):
        return
    for row in active_rows():
        if row.session.run_id != run_id:
            continue
        pending_run_ids.discard(run_id)
        stream_drain.close(run_id)


def _yield_pending_wire(
    pending_events_provider: Callable[[], list[dict[str, object]]] | None,
    *,
    active_rows: Callable[[], tuple[ScheduledStreamRow[EventT], ...]],
    pending_run_ids: set[str],
    terminal_types: frozenset[str],
) -> Iterator[dict[str, object]]:
    """Yield the pending wire; a pending terminal closes the run that emitted it.

    A pending complete/error is the terminal of the run named by its ``runId``.
    That run's queue is closed, and its id dropped from ``pending_run_ids``,
    before the caller next reads the queues, so an already-queued progress or
    solution cannot reopen a finished row on the client.
    """
    if pending_events_provider is None:
        return
    for event in pending_events_provider():
        yield event
        if event.get("type") in terminal_types:
            _close_pending_terminal_run(
                event,
                active_rows=active_rows,
                pending_run_ids=pending_run_ids,
            )


def _yield_row_event(
    row: ScheduledStreamRow[EventT],
    raw_event: EventT,
    *,
    tag_player_id: bool,
    event_to_wire_events: Callable[
        [ScheduledStreamRow[EventT], EventT],
        Iterator[dict[str, object]],
    ],
    tag_event: Callable[[dict[str, object], int], dict[str, object]] | None,
    terminal_types: frozenset[str],
    pending_events_provider: Callable[[], list[dict[str, object]]] | None,
    active_rows: Callable[[], tuple[ScheduledStreamRow[EventT], ...]],
    pending_run_ids: set[str],
) -> Generator[dict[str, object], None, bool]:
    """Yield pending wire, then one queued raw event; return True when the run is finished.

    ``raw_event`` was already taken from the row's queue, so its run's paint is on
    pending wire or delivered: yielding pending wire here puts the paint first.
    ``raw_event`` is then dropped when that wire held the run's terminal, when the
    run is cancelled, or when a newer run has replaced this one on the row, since
    the newer run's paint may be delivered already. Cancellation is read after the
    pending wire because a cancel can land while that wire is being delivered.

    A terminal closes the row's drain, is yielded, and ends the expansion: no
    later wire event from the same raw event is yielded. After True the caller
    must read nothing more from the row's queue.
    """
    yield from _yield_pending_wire(
        pending_events_provider,
        active_rows=active_rows,
        pending_run_ids=pending_run_ids,
        terminal_types=terminal_types,
    )
    run_id = row.session.run_id
    is_installed = any(active_row.session.run_id == run_id for active_row in active_rows())
    if _observe_finished(row.session) or not is_installed:
        return True
    for event in event_to_wire_events(row, raw_event):
        if tag_player_id and tag_event is not None:
            event = tag_event(event, row.player_id)
        if event.get("type") in terminal_types:
            stream_drain.close(run_id)
            yield event
            return True
        yield event
    return False


def drain_available_multiplex_events(
    rows: tuple[ScheduledStreamRow[EventT], ...],
    *,
    tag_player_id: bool,
    row_provider: Callable[[], tuple[ScheduledStreamRow[EventT], ...]] | None = None,
    pending_events_provider: Callable[[], list[dict[str, object]]] | None = None,
    event_to_wire_events: Callable[
        [ScheduledStreamRow[EventT], EventT],
        Iterator[dict[str, object]],
    ],
    tag_event: Callable[[dict[str, object], int], dict[str, object]] | None = None,
    terminal_types: frozenset[str] = frozenset({"complete", "error"}),
) -> Iterator[dict[str, object]]:
    """Yield the pending wire, then any events already queued, without blocking.

    The rows read are those installed once the pending wire has been yielded. A
    row's queued terminal is the last event delivered for its run: reading that
    row stops there, and anything queued after it stays unread.
    """

    def active_rows() -> tuple[ScheduledStreamRow[EventT], ...]:
        return rows if row_provider is None else row_provider()

    pending_run_ids: set[str] = set()
    yield from _yield_pending_wire(
        pending_events_provider,
        active_rows=active_rows,
        pending_run_ids=pending_run_ids,
        terminal_types=terminal_types,
    )
    for row in active_rows():
        if _observe_finished(row.session):
            continue
        while True:
            try:
                raw_event = row.session.event_queue.get_nowait()
            except queue.Empty:
                break
            is_finished = yield from _yield_row_event(
                row,
                raw_event,
                tag_player_id=tag_player_id,
                event_to_wire_events=event_to_wire_events,
                tag_event=tag_event,
                terminal_types=terminal_types,
                pending_events_provider=pending_events_provider,
                active_rows=active_rows,
                pending_run_ids=pending_run_ids,
            )
            if is_finished:
                break


def iter_multiplexed_stream_events(
    rows: tuple[ScheduledStreamRow[EventT], ...],
    *,
    tag_player_id: bool,
    is_stream_active: Callable[[], bool] | None = None,
    row_provider: Callable[[], tuple[ScheduledStreamRow[EventT], ...]] | None = None,
    pending_events_provider: Callable[[], list[dict[str, object]]] | None = None,
    wake_event: threading.Event | None = None,
    event_to_wire_events: Callable[
        [ScheduledStreamRow[EventT], EventT],
        Iterator[dict[str, object]],
    ],
    tag_event: Callable[[dict[str, object], int], dict[str, object]] | None = None,
    terminal_types: frozenset[str] = frozenset({"complete", "error"}),
    multiplex_wait_seconds: float = _DEFAULT_MULTIPLEX_WAIT_SECONDS,
) -> Iterator[dict[str, object]]:
    """Round-robin blocking reads across row event queues until rows finish.

    When ``is_stream_active`` is provided, keep waiting (including on ``wake_event``)
    while the table stream remains active so in-place row reschedule can enqueue work
    after every row has already reached a terminal event.

    A row's queued terminal is the last event delivered for its run: it closes
    the drain and drops the run from pending, and anything queued after it stays
    unread.
    """

    def active_rows() -> tuple[ScheduledStreamRow[EventT], ...]:
        if row_provider is not None:
            return row_provider()
        return rows

    def refresh_pending_run_ids() -> set[str]:
        return {row.session.run_id for row in active_rows() if not _observe_finished(row.session)}

    def wait_and_refresh_pending() -> set[str]:
        """Block briefly, then rebuild pending from current rows.

        Must not busy-spin: mid-reschedule windows can leave pending run ids with
        an empty ``row_provider`` result, and ``continue`` without a wait pegs CPU.
        """
        if wake_event is not None:
            wake_event.wait(timeout=multiplex_wait_seconds)
            if wake_event.is_set():
                wake_event.clear()
        else:
            time.sleep(multiplex_wait_seconds)
        return refresh_pending_run_ids()

    pending_run_ids = refresh_pending_run_ids()
    cursor = 0

    def should_continue() -> bool:
        if is_stream_active is not None:
            return is_stream_active()
        return bool(pending_run_ids)

    while should_continue():
        if is_stream_active is not None and not is_stream_active():
            return
        yield from _yield_pending_wire(
            pending_events_provider,
            active_rows=active_rows,
            pending_run_ids=pending_run_ids,
            terminal_types=terminal_types,
        )
        if not pending_run_ids:
            pending_run_ids = wait_and_refresh_pending()
            continue
        current_rows = list(active_rows())
        if not current_rows:
            pending_run_ids = wait_and_refresh_pending()
            continue
        row = current_rows[cursor % len(current_rows)]
        cursor += 1
        if row.session.run_id not in pending_run_ids:
            # Stale pending vs current rows (e.g. reschedule replaced run_id). After a
            # full pass with no match, wait and rebuild pending instead of spinning.
            if cursor % len(current_rows) == 0:
                pending_run_ids = wait_and_refresh_pending()
            continue
        if _observe_finished(row.session):
            pending_run_ids.discard(row.session.run_id)
            continue
        try:
            raw_event = row.session.event_queue.get(timeout=multiplex_wait_seconds)
        except queue.Empty:
            if wake_event is not None and wake_event.is_set():
                wake_event.clear()
                pending_run_ids = refresh_pending_run_ids()
            continue
        is_finished = yield from _yield_row_event(
            row,
            raw_event,
            tag_player_id=tag_player_id,
            event_to_wire_events=event_to_wire_events,
            tag_event=tag_event,
            terminal_types=terminal_types,
            pending_events_provider=pending_events_provider,
            active_rows=active_rows,
            pending_run_ids=pending_run_ids,
        )
        if is_finished:
            pending_run_ids.discard(row.session.run_id)
