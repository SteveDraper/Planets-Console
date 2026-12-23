"""Unit tests for shared table-stream multiplex draining."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.multiplex import (
    drain_available_multiplex_events,
    iter_multiplexed_stream_events,
)
from api.streaming.table_stream.row_stream_resolution import (
    RowStreamDelivery,
    RowStreamResolutionState,
    RowStreamResolutionTrigger,
)
from api.streaming.table_stream.row_stream_resolution_registry import (
    get_stream_resolution,
    reset_stream_resolution_registry_for_tests,
    transition_stream_resolution,
)

from tests.table_stream_multiplex_helpers import (
    active_until_drains_close,
    read_until_drains_close,
)


class _CancelToken:
    def __init__(self) -> None:
        self._cancelled = False

    def is_cancelled(self) -> bool:
        return self._cancelled

    def cancel(self) -> None:
        self._cancelled = True


class _Session:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.event_queue: queue.Queue[dict[str, object]] = queue.Queue()
        self.cancel_token = _CancelToken()


class _Row:
    def __init__(self, player_id: int, session: _Session) -> None:
        self.player_id = player_id
        self.session = session


def test_multiplex_does_not_busy_spin_while_no_row_is_installed():
    """Mid-reschedule: an active stream whose row provider is empty must wait, not peg CPU."""
    reset_stream_resolution_registry_for_tests()
    try:
        ghost = _Session("ghost-run")
        rows_holder: list[_Row] = [_Row(1, ghost)]
        stream_active = True
        wake = threading.Event()
        iterations = {"n": 0}

        def row_provider() -> tuple[_Row, ...]:
            iterations["n"] += 1
            return tuple(rows_holder)

        def consume() -> None:
            for _ in iter_multiplexed_stream_events(
                (),
                tag_player_id=True,
                is_stream_active=lambda: stream_active,
                row_provider=row_provider,
                wake_event=wake,
                event_to_wire_events=lambda row, event: iter((event,)),
                tag_event=lambda event, player_id: {**event, "playerId": player_id},
                multiplex_wait_seconds=0.02,
            ):
                pass

        thread = threading.Thread(target=consume, daemon=True)
        thread.start()
        time.sleep(0.05)
        # Drop all rows while the ghost run is still open (no terminal event).
        rows_holder.clear()
        before = iterations["n"]
        time.sleep(0.15)
        after = iterations["n"]
        stream_active = False
        wake.set()
        thread.join(timeout=1.0)

        # With a 20ms wait, ~150ms of empty-rows time should be tens of iterations, not
        # hundreds of thousands from a tight continue loop.
        assert after - before < 50
    finally:
        reset_stream_resolution_registry_for_tests()


def test_blocking_multiplex_marks_closed_on_terminal():
    """A yielded terminal closes its run's drain while the stream stays active.

    Every pass reads the installed rows whose drain is open, so a terminal that
    left its drain open would keep a finished row being read.
    """
    reset_stream_resolution_registry_for_tests()
    try:
        session_a = _Session("run-a")
        session_b = _Session("run-b")
        rows = (_Row(1, session_a), _Row(2, session_b))
        wake = threading.Event()
        stream_active = True
        seen: list[dict[str, object]] = []

        def consume() -> None:
            for event in iter_multiplexed_stream_events(
                rows,
                tag_player_id=True,
                is_stream_active=lambda: stream_active,
                row_provider=lambda: rows,
                wake_event=wake,
                event_to_wire_events=lambda row, event: iter((event,)),
                tag_event=lambda event, player_id: {**event, "playerId": player_id},
                multiplex_wait_seconds=0.02,
            ):
                seen.append(event)
                if stream_drain.is_closed("run-a") and stream_drain.is_closed("run-b"):
                    nonlocal_stream_stop()

        def nonlocal_stream_stop() -> None:
            nonlocal stream_active
            stream_active = False
            wake.set()

        thread = threading.Thread(target=consume, daemon=True)
        thread.start()
        session_a.event_queue.put({"type": "complete", "summary": "a done"})
        session_b.event_queue.put({"type": "complete", "summary": "b done"})
        wake.set()
        thread.join(timeout=2.0)

        assert {event.get("playerId") for event in seen} == {1, 2}
        assert stream_drain.is_closed("run-a")
        assert stream_drain.is_closed("run-b")
        assert not thread.is_alive()
    finally:
        reset_stream_resolution_registry_for_tests()


def test_multiplex_cancel_finish_seals_canceled_and_silences_late_terminals():
    """Cancel-silent finish must CANCELED + close drain, not leave OPEN+closed."""
    reset_stream_resolution_registry_for_tests()
    try:
        session = _Session("cancel-run")
        session.cancel_token.cancel()
        rows = (_Row(1, session),)
        wake = threading.Event()
        stream_active = True

        def consume() -> None:
            nonlocal stream_active
            for _ in iter_multiplexed_stream_events(
                rows,
                tag_player_id=True,
                is_stream_active=lambda: stream_active,
                row_provider=lambda: rows,
                wake_event=wake,
                event_to_wire_events=lambda row, event: iter((event,)),
                tag_event=lambda event, player_id: {**event, "playerId": player_id},
                multiplex_wait_seconds=0.02,
            ):
                pass

        thread = threading.Thread(target=consume, daemon=True)
        thread.start()
        wake.set()
        # Allow multiplex to notice cancel and seal.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            resolution = get_stream_resolution("cancel-run")
            if (
                resolution is not None
                and resolution.state is RowStreamResolutionState.CANCELED
                and stream_drain.is_closed("cancel-run")
            ):
                break
            time.sleep(0.01)
        stream_active = False
        wake.set()
        thread.join(timeout=2.0)

        resolution = get_stream_resolution("cancel-run")
        assert resolution is not None
        assert resolution.state is RowStreamResolutionState.CANCELED
        assert stream_drain.is_closed("cancel-run")
        assert (
            transition_stream_resolution(
                "cancel-run",
                RowStreamResolutionTrigger.DURABLE_FAILURE,
            )
            is RowStreamDelivery.SILENCE
        )
        assert not thread.is_alive()
    finally:
        reset_stream_resolution_registry_for_tests()


def test_pending_terminal_is_not_followed_by_queued_progress():
    """A pending complete must finish the row before a queued progress is applied.

    The client treats progress after a finished row as a new search. Reading that
    leftover progress after the durable complete puts the badge back to searching
    with no further compute.
    """
    reset_stream_resolution_registry_for_tests()
    try:
        session = _Session("run-a")
        session.event_queue.put({"type": "progress", "policyStepId": "full_components"})
        rows = (_Row(25, session),)
        pending_holder = [
            {
                "type": "complete",
                "playerId": 25,
                "runId": "run-a",
                "isComplete": True,
                "summary": "exact",
            }
        ]
        seen = _consume_until(
            rows,
            pending_holder,
            stop_when=lambda event: event.get("type") == "complete",
        )

        assert [event.get("type") for event in seen] == ["complete"]
        assert stream_drain.is_closed("run-a")
    finally:
        reset_stream_resolution_registry_for_tests()


def test_pending_terminal_for_replaced_run_leaves_newer_run_open():
    """A pending complete from run A must not seal run B, the newer row for that player."""
    reset_stream_resolution_registry_for_tests()
    try:
        newer = _Session("run-b")
        newer.event_queue.put({"type": "progress", "policyStepId": "full_components"})
        rows = (_Row(25, newer),)
        pending_holder = [
            {
                "type": "complete",
                "playerId": 25,
                "runId": "run-a",
                "isComplete": True,
                "summary": "exact",
            }
        ]
        seen = _consume_until(
            rows,
            pending_holder,
            stop_when=lambda event: event.get("type") == "progress",
        )

        assert [event.get("type") for event in seen] == ["complete", "progress"]
        assert not stream_drain.is_closed("run-b")
    finally:
        reset_stream_resolution_registry_for_tests()


def test_pending_terminal_without_run_id_closes_no_row():
    """A pending terminal that names no run must not seal the player's live row."""
    reset_stream_resolution_registry_for_tests()
    try:
        session = _Session("run-a")
        session.event_queue.put({"type": "progress", "policyStepId": "full_components"})
        rows = (_Row(25, session),)
        pending_holder: list[dict[str, object]] = [
            {"type": "complete", "playerId": 25, "isComplete": True, "summary": "cached"}
        ]
        seen = _consume_until(
            rows,
            pending_holder,
            stop_when=lambda event: event.get("type") == "progress",
        )

        assert [event.get("type") for event in seen] == ["complete", "progress"]
        assert not stream_drain.is_closed("run-a")
    finally:
        reset_stream_resolution_registry_for_tests()


def _expand_complete_then_extra(row: _Row, event: dict[str, object]):
    """Expand one raw event into a terminal followed by a trailing wire event."""
    yield event
    yield {"type": "work_accepted"}


def test_drain_available_stops_reading_a_row_after_its_queued_terminal():
    """A queued complete ends the row: the work_accepted queued after it stays unread."""
    reset_stream_resolution_registry_for_tests()
    try:
        session = _Session("run-a")
        session.event_queue.put({"type": "complete", "summary": "done"})
        session.event_queue.put({"type": "work_accepted"})
        rows = (_Row(25, session),)

        seen = list(
            drain_available_multiplex_events(
                rows,
                tag_player_id=True,
                event_to_wire_events=lambda row, event: iter((event,)),
                tag_event=lambda event, player_id: {**event, "playerId": player_id},
            )
        )

        assert [event.get("type") for event in seen] == ["complete"]
        assert seen[0]["playerId"] == 25
        assert stream_drain.is_closed("run-a")
        assert session.event_queue.qsize() == 1
    finally:
        reset_stream_resolution_registry_for_tests()


def test_drain_available_yields_nothing_after_a_terminal_mid_expansion():
    """A raw event expanding to [complete, x] delivers only the complete."""
    reset_stream_resolution_registry_for_tests()
    try:
        session = _Session("run-a")
        session.event_queue.put({"type": "complete", "summary": "done"})
        rows = (_Row(25, session),)

        seen = list(
            drain_available_multiplex_events(
                rows,
                tag_player_id=False,
                event_to_wire_events=_expand_complete_then_extra,
            )
        )

        assert [event.get("type") for event in seen] == ["complete"]
        assert stream_drain.is_closed("run-a")
    finally:
        reset_stream_resolution_registry_for_tests()


def test_blocking_multiplex_yields_nothing_after_a_terminal_mid_expansion():
    """The blocking loop delivers only the complete from a [complete, x] expansion."""
    reset_stream_resolution_registry_for_tests()
    try:
        session = _Session("run-a")
        session.event_queue.put({"type": "complete", "summary": "done"})
        session.event_queue.put({"type": "work_accepted"})
        rows = (_Row(25, session),)

        seen = read_until_drains_close(
            rows,
            tag_player_id=False,
            event_to_wire_events=_expand_complete_then_extra,
        )

        assert [event.get("type") for event in seen] == ["complete"]
        assert stream_drain.is_closed("run-a")
        assert session.event_queue.qsize() == 1
    finally:
        reset_stream_resolution_registry_for_tests()


def test_blocking_multiplex_reads_nothing_from_a_row_drained_to_its_terminal():
    """After drain_available delivers a row's terminal, the blocking loop yields nothing."""
    reset_stream_resolution_registry_for_tests()
    try:
        session = _Session("run-a")
        session.event_queue.put({"type": "complete", "summary": "done"})
        session.event_queue.put({"type": "work_accepted"})
        rows = (_Row(25, session),)
        drained = list(
            drain_available_multiplex_events(
                rows,
                tag_player_id=False,
                event_to_wire_events=lambda row, event: iter((event,)),
            )
        )

        active_passes = iter([True, True])
        seen = list(
            iter_multiplexed_stream_events(
                rows,
                tag_player_id=False,
                is_stream_active=lambda: next(active_passes, False),
                wake_event=threading.Event(),
                event_to_wire_events=lambda row, event: iter((event,)),
                multiplex_wait_seconds=0.02,
            )
        )

        assert [event.get("type") for event in drained] == ["complete"]
        assert seen == []
        assert session.event_queue.qsize() == 1
    finally:
        reset_stream_resolution_registry_for_tests()


def test_durable_complete_drain_close_is_not_reopened_as_soft():
    """A durably completed row stays drain-closed: soft reopen refuses it."""
    reset_stream_resolution_registry_for_tests()
    try:
        transition_stream_resolution("run-a", RowStreamResolutionTrigger.DURABLE_COMPLETE)
        stream_drain.close("run-a")

        assert stream_drain.reopen_if_soft("run-a") is False
        assert stream_drain.is_closed("run-a")
    finally:
        reset_stream_resolution_registry_for_tests()


def _consume_until(
    rows: tuple[_Row, ...],
    pending_holder: list[dict[str, object]],
    *,
    stop_when: Callable[[dict[str, object]], bool],
) -> list[dict[str, object]]:
    """Drain one pending batch then row queues until ``stop_when`` matches."""
    wake = threading.Event()
    flags = {"active": True}
    seen: list[dict[str, object]] = []

    def consume() -> None:
        for event in iter_multiplexed_stream_events(
            rows,
            tag_player_id=True,
            is_stream_active=lambda: flags["active"],
            row_provider=lambda: rows,
            pending_events_provider=lambda: [pending_holder.pop()] if pending_holder else [],
            wake_event=wake,
            event_to_wire_events=lambda row, event: iter((event,)),
            tag_event=lambda event, player_id: {**event, "playerId": player_id},
            multiplex_wait_seconds=0.02,
        ):
            seen.append(event)
            if stop_when(event):
                flags["active"] = False
                wake.set()

    thread = threading.Thread(target=consume, daemon=True)
    thread.start()
    wake.set()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    return seen


@dataclass
class _ReadmittingStream:
    """Rows and pending wire of a stream whose re-admit lands at a chosen pending read.

    ``at_read`` maps a pending read, counted from 1, to what happens at it. The
    first read precedes any queue read; the second follows the first event taken
    from a queue. The stream ends once every row's drain is closed, or when a test
    clears ``is_active`` to end it with a run still open.
    """

    rows: tuple[_Row, ...]
    at_read: dict[int, Callable[[], list[dict[str, object]]]]
    read_count: int = 0
    is_active: bool = True

    def pending(self) -> list[dict[str, object]]:
        self.read_count += 1
        action = self.at_read.get(self.read_count)
        return [] if action is None else action()


def _drain_available(
    stream: _ReadmittingStream, **loop_arguments: object
) -> Iterator[dict[str, object]]:
    return drain_available_multiplex_events(stream.rows, **loop_arguments)


def _iter_blocking(
    stream: _ReadmittingStream, **loop_arguments: object
) -> Iterator[dict[str, object]]:
    has_open_run = active_until_drains_close(lambda: stream.rows)
    return iter_multiplexed_stream_events(
        stream.rows,
        is_stream_active=lambda: stream.is_active and has_open_run(),
        wake_event=threading.Event(),
        **loop_arguments,
    )


@pytest.fixture(
    params=[_drain_available, _iter_blocking],
    ids=["drain-available", "blocking"],
)
def read_stream(request) -> Iterator[Callable[..., list[dict[str, object]]]]:
    """Read a stream to its end through one of the two multiplex loops.

    ``on_event`` runs as each event is received, while the loop is suspended on it.
    """

    def read(
        stream: _ReadmittingStream,
        *,
        on_event: Callable[[dict[str, object]], None] = lambda event: None,
    ) -> list[dict[str, object]]:
        seen: list[dict[str, object]] = []
        for event in request.param(
            stream,
            tag_player_id=False,
            row_provider=lambda: stream.rows,
            pending_events_provider=stream.pending,
            event_to_wire_events=lambda row, event: iter((event,)),
        ):
            seen.append(event)
            on_event(event)
        return seen

    reset_stream_resolution_registry_for_tests()
    yield read
    reset_stream_resolution_registry_for_tests()


def test_a_paint_pushed_after_the_pending_read_precedes_its_runs_results(read_stream):
    """The paint and the results land between a loop's pending read and its queue read."""
    session = _Session("run-a")
    paint = {"type": "roster_paint"}
    results = [{"type": "ledger_updated"}, {"type": "complete"}]

    def finish_run_after_this_read() -> list[dict[str, object]]:
        for event in results:
            session.event_queue.put(event)
        return []

    stream = _ReadmittingStream(
        rows=(_Row(1, session),),
        at_read={1: finish_run_after_this_read, 2: lambda: [paint]},
    )

    assert read_stream(stream) == [paint, *results]


def test_a_replaced_runs_event_is_dropped_once_the_newer_run_has_painted(read_stream):
    """A re-admit replaces the run whose event was just taken: only its paint is delivered."""
    replaced = _Session("run-a")
    replaced.event_queue.put({"type": "ledger_updated"})
    replaced.event_queue.put({"type": "complete"})
    paint = {"type": "roster_paint"}

    def replace_run() -> list[dict[str, object]]:
        stream.rows = (_Row(1, _Session("run-b")),)
        stream.is_active = False
        return [paint]

    stream = _ReadmittingStream(rows=(_Row(1, replaced),), at_read={2: replace_run})

    assert read_stream(stream) == [paint]
    assert not stream_drain.is_closed("run-b")


def test_a_pending_terminal_drops_the_event_just_taken_from_its_run(read_stream):
    session = _Session("run-a")
    session.event_queue.put({"type": "progress"})
    terminal = {"type": "error", "runId": "run-a"}
    stream = _ReadmittingStream(rows=(_Row(1, session),), at_read={2: lambda: [terminal]})

    assert read_stream(stream) == [terminal]
    assert stream_drain.is_closed("run-a")


class _CancelledDuringFirstGetQueue(queue.Queue[dict[str, object]]):
    """A run's queue whose first ``get`` cancels the run, then receives one event.

    That ``get`` returns the event, as a blocked one does when a cancel and a
    late event land while it waits.
    """

    def __init__(self, cancel_token: _CancelToken) -> None:
        super().__init__()
        self._cancel_token = cancel_token

    def get(self, block: bool = True, timeout: float | None = None) -> dict[str, object]:
        if not self._cancel_token.is_cancelled():
            self._cancel_token.cancel()
            self.put({"type": "progress"})
        return super().get(block, timeout)


def _assert_sealed_canceled(run_id: str) -> None:
    resolution = get_stream_resolution(run_id)
    assert resolution is not None
    assert resolution.state is RowStreamResolutionState.CANCELED
    assert stream_drain.is_closed(run_id)


def test_an_event_taken_after_its_run_was_cancelled_is_dropped(read_stream):
    """The cancel lands inside the queue read that takes the event."""
    session = _Session("run-a")
    session.event_queue = _CancelledDuringFirstGetQueue(session.cancel_token)
    stream = _ReadmittingStream(rows=(_Row(1, session),), at_read={})

    assert read_stream(stream) == []
    assert session.event_queue.empty()
    _assert_sealed_canceled("run-a")


def test_a_cancel_during_the_pending_yield_drops_the_event_already_taken(read_stream):
    """The paint is yielded after an event was taken; the cancel lands while it is delivered."""
    session = _Session("run-a")
    for event_type in ("work_accepted", "progress", "complete"):
        session.event_queue.put({"type": event_type})
    paint = {"type": "roster_paint"}
    stream = _ReadmittingStream(rows=(_Row(1, session),), at_read={2: lambda: [paint]})

    def cancel_on_paint(event: dict[str, object]) -> None:
        if event is paint:
            session.cancel_token.cancel()

    assert read_stream(stream, on_event=cancel_on_paint) == [paint]
    _assert_sealed_canceled("run-a")


def test_a_run_cancelled_before_the_read_leaves_its_queue_unread(read_stream):
    session = _Session("run-a")
    for event_type in ("progress", "complete"):
        session.event_queue.put({"type": event_type})
    session.cancel_token.cancel()
    stream = _ReadmittingStream(rows=(_Row(1, session),), at_read={})

    assert read_stream(stream) == []
    assert session.event_queue.qsize() == 2
    _assert_sealed_canceled("run-a")
