"""Connect admission as attempts: a reschedule that overtakes or precedes connect owns the row."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import pytest
from api.streaming.table_stream.connect import AdmissionAttempt, AdmissionDispatch
from api.streaming.table_stream.controller_base import AdmissionInstallMode
from api.streaming.table_stream.scoped_connect import iter_table_stream_connect_with_scope

from tests.table_stream_recording_controller import Admission, PlayerRow, RecordingController
from tests.table_stream_test_helpers import RecordingTableStreamScheduler

_OPEN = {"type": "open"}


@dataclass
class _RecordingConnectPolicy:
    """A connect policy over a ``RecordingController``.

    ``after_dispatch`` runs a callback once connect's dispatch for a player
    has registered its run, before connect installs it.
    """

    controller: RecordingController
    after_dispatch: dict[int, Callable[[], None]] = field(default_factory=dict)
    dispatched_player_ids: list[int] = field(default_factory=list)

    def preamble_events(self) -> tuple[dict[str, object], ...]:
        return (_OPEN,)

    def attach(self) -> None:
        pass

    def detach(self) -> None:
        pass

    def owns_table_stream(self) -> bool:
        return True

    def resolve_admission(self, player_id: int) -> Admission:
        return self.controller.resolve(player_id)

    def dispatch_admission(
        self, player_id: int, admission: Admission
    ) -> AdmissionDispatch[PlayerRow]:
        self.dispatched_player_ids.append(player_id)
        dispatch = self.controller.dispatch_admission(player_id, admission)
        callback = self.after_dispatch.pop(player_id, None)
        if callback is not None:
            callback()
        return dispatch

    def current_scheduled_rows(self) -> tuple[PlayerRow, ...]:
        return self.controller.current_scheduled_rows()

    def begin_connect_attempt(self, player_id: int) -> AdmissionAttempt | None:
        return self.controller.begin_connect_attempt(player_id)

    def install_connect_dispatch(
        self, attempt: AdmissionAttempt, dispatch: AdmissionDispatch[PlayerRow]
    ) -> bool:
        return self.controller.install_admission_dispatch(
            attempt, dispatch, mode=AdmissionInstallMode.CONNECT
        )

    def run_admission_submit(
        self, attempt: AdmissionAttempt, dispatch: AdmissionDispatch[PlayerRow]
    ) -> None:
        self.controller.run_admission_submit(attempt, dispatch)

    def drain_pending_wire_events(self) -> list[dict[str, object]]:
        return self.controller.drain_pending_wire_events()

    def wake_multiplex(self) -> threading.Event:
        return self.controller.wake_multiplex

    def multiplex_event_to_wire_events(
        self, row: PlayerRow, raw_event: dict[str, object]
    ) -> Iterator[dict[str, object]]:
        yield raw_event

    def tag_event(self, event: dict[str, object], player_id: int) -> dict[str, object]:
        return event

    def terminal_types(self) -> frozenset[str]:
        return frozenset({"complete", "error"})


def _complete(player_id: int, run_id: str) -> dict[str, object]:
    return {"type": "complete", "playerId": player_id, "runId": run_id}


def _queue_terminal(controller: RecordingController, player_id: int) -> dict[str, object]:
    """Queue a terminal on the player's installed row; return it."""
    row = controller.scheduled_rows[player_id]
    terminal = _complete(player_id, row.session.run_id)
    row.session.event_queue.put(terminal)
    return terminal


@dataclass
class _ConnectRunner:
    """Opens connects over a policy and closes them when the test ends.

    A stream stays owned, so its multiplex waits for more events; the test
    reads as many as it expects.
    """

    make_scheduler: Callable[[str], RecordingTableStreamScheduler]
    streams: list[Iterator[dict[str, object]]] = field(default_factory=list)

    def stream(self, policy: _RecordingConnectPolicy) -> Iterator[dict[str, object]]:
        stream = iter_table_stream_connect_with_scope(
            scheduler=self.make_scheduler("token"),
            scope="scope",
            policy_factory=lambda _token: policy,
            player_ids=policy.controller.player_ids,
        )
        self.streams.append(stream)
        return stream

    def __call__(self, policy: _RecordingConnectPolicy, count: int) -> list[dict[str, object]]:
        """Open a connect and return its first ``count`` events."""
        stream = self.stream(policy)
        return [next(stream) for _ in range(count)]


@pytest.fixture
def connect(
    make_recording_table_stream_scheduler: Callable[[str], RecordingTableStreamScheduler],
) -> Iterator[_ConnectRunner]:
    runner = _ConnectRunner(make_recording_table_stream_scheduler)
    yield runner
    for stream in runner.streams:
        stream.close()


@pytest.mark.parametrize(
    ("reschedule", "is_cancelled_up_front"),
    [
        (RecordingController.reschedule_player, True),
        (RecordingController.reschedule_player_without_run_lookup, False),
    ],
    ids=["run-lookup", "no-run-lookup"],
)
def test_a_connect_install_overtaken_by_a_reschedule_installs_nothing(
    connect,
    reschedule: Callable[[RecordingController, int], bool],
    is_cancelled_up_front: bool,
):
    controller = RecordingController(stream_token="token", player_ids=(1,))
    policy = _RecordingConnectPolicy(controller)
    connect_run_ids: list[str] = []

    def reschedule_over_connect() -> None:
        connect_run_ids.append(controller.active_run_id(1))
        assert reschedule(controller, 1)
        _queue_terminal(controller, 1)

    policy.after_dispatch[1] = reschedule_over_connect

    events = connect(policy, 3)

    [connect_run_id] = connect_run_ids
    replacement_run_id = controller.run_id(1)
    assert events == [
        _OPEN,
        {"type": "prelude", "playerId": 1},
        _complete(1, replacement_run_id),
    ]
    assert controller.cancelled == ([connect_run_id] if is_cancelled_up_front else [])
    assert controller.released == [connect_run_id]
    assert controller.submitted == [replacement_run_id]
    assert controller.live_run_ids() == {replacement_run_id}


def test_a_stale_connect_attempt_yields_nothing_and_the_multiplex_still_starts(connect):
    controller = RecordingController(stream_token="token", player_ids=(1,))
    policy = _RecordingConnectPolicy(controller)
    replacement_terminals: list[dict[str, object]] = []

    def reschedule_then_finish() -> None:
        assert controller.reschedule_player(1)
        controller.drain_pending_wire_events()
        replacement_terminals.append(_queue_terminal(controller, 1))

    policy.after_dispatch[1] = reschedule_then_finish

    events = connect(policy, 2)

    assert events == [_OPEN, *replacement_terminals]


def test_connect_skips_a_player_a_reschedule_all_attempted_first(connect):
    controller = RecordingController(stream_token="token", player_ids=(1, 2))
    policy = _RecordingConnectPolicy(controller)

    def reschedule_every_player() -> None:
        assert controller.reschedule_every_player()
        for player_id in controller.player_ids:
            _queue_terminal(controller, player_id)

    policy.after_dispatch[1] = reschedule_every_player

    events = connect(policy, 5)

    assert policy.dispatched_player_ids == [1]
    assert events == [
        _OPEN,
        {"type": "prelude", "playerId": 1},
        {"type": "prelude", "playerId": 2},
        _complete(1, controller.run_id(1)),
        _complete(2, controller.run_id(2)),
    ]
    assert sorted(controller.submitted) == sorted(controller.run_id(p) for p in (1, 2))


def test_a_skipped_players_prelude_is_yielded_before_its_terminal(connect):
    controller = RecordingController(stream_token="token", player_ids=(1, 2))
    policy = _RecordingConnectPolicy(controller)

    def reschedule_the_next_player() -> None:
        assert controller.reschedule_player(2)
        _queue_terminal(controller, 2)

    policy.after_dispatch[1] = reschedule_the_next_player

    events = connect(policy, 4)

    assert policy.dispatched_player_ids == [1]
    assert events == [
        _OPEN,
        {"type": "prelude", "playerId": 1},
        {"type": "prelude", "playerId": 2},
        _complete(2, controller.run_id(2)),
    ]
    assert controller.submitted == [controller.run_id(2), controller.run_id(1)]


@pytest.mark.parametrize(
    "player_ids",
    [(1,), (1, 2)],
    ids=["multiplex", "pre-multiplex-drain"],
)
def test_a_readmit_during_a_pending_yield_paints_before_its_run_finishes(connect, player_ids):
    """A re-admit lands while the stream is still writing an earlier pending paint.

    With one player no submit is deferred, so the multiplex reads the row. With
    two, player 2's deferred submit makes the pre-multiplex drain read it.
    """
    controller = RecordingController(stream_token="token", player_ids=player_ids)
    policy = _RecordingConnectPolicy(controller)

    def reschedule_over_connect() -> None:
        assert controller.reschedule_player(1)

    policy.after_dispatch[1] = reschedule_over_connect
    paint = {"type": "prelude", "playerId": 1}
    stream = connect.stream(policy)
    assert next(event for event in stream if event == paint)

    assert controller.reschedule_player(1)
    terminal = _queue_terminal(controller, 1)

    assert [next(stream), next(stream)] == [paint, terminal]
