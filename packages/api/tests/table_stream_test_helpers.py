"""Shared doubles for table-stream connect tests."""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from api.analytics.military_score_inference.prior_mining.mine_stock import (
    load_mine_stock_for_category,
)
from api.analytics.walk_row_reschedule import reschedule_walk_rows
from api.concepts.game_category import GameCategory
from api.off_lock_runner import OffLockRunner
from api.streaming.table_stream.connect import AdmissionAttempt, AdmissionDispatch
from api.streaming.table_stream.controller_base import (
    AdmissionInstallMode,
    TableStreamControllerBase,
)
from api.streaming.table_stream.scoped_connect import iter_table_stream_connect_with_scope
from api.streaming.table_stream.stream_scheduler import TableStreamScheduler


def end_stream_inline[ScopeT](
    scheduler: TableStreamScheduler[ScopeT], scope: ScopeT, stream_token: str
) -> None:
    """Run the scheduler's end of one stream on the calling thread, as its off-lock runner would.

    For tests that open a stream without a connect generator; the caller must
    hold no lock the end takes.
    """
    scheduler.end_table_stream(scope, stream_token)


def install_scheduled_row[ScheduledT, AdmissionT](
    controller: TableStreamControllerBase[ScheduledT, AdmissionT],
    player_id: int,
    row: ScheduledT,
) -> AdmissionAttempt:
    """Install ``row`` for ``player_id`` as a new admission attempt; return the attempt.

    The attempt makes every earlier attempt for the player stale, as a
    reschedule's would. The row is installed only, with no wire and no submit.
    """
    with controller.stream_lock:
        attempt = controller._begin_attempt_locked(player_id)
    assert controller.install_admission_dispatch(
        attempt, AdmissionDispatch(scheduled=row), mode=AdmissionInstallMode.CONNECT
    )
    return attempt


@dataclass(frozen=True)
class _WalkKey:
    player_id: int


@dataclass(frozen=True)
class _LiveStream:
    controller: TableStreamControllerBase

    def is_live(self) -> bool:
        return True


@dataclass(frozen=True)
class _WalkRow:
    key: _WalkKey
    stream: _LiveStream


def wake_rows(controller: TableStreamControllerBase, player_ids: Iterable[int]) -> None:
    """Wake the players' rows in order, as one wake over ``controller``'s live stream does."""
    reschedule_walk_rows(
        _WalkRow(key=_WalkKey(player_id), stream=_LiveStream(controller))
        for player_id in player_ids
    )


STREAM_END_WAIT_SECONDS = 2.0


def wait_for_stream_ends(scheduler: TableStreamScheduler) -> None:
    """Wait until every stream end posted to the scheduler's off-lock runner has run."""
    assert scheduler.off_lock_runner.drain(timeout=STREAM_END_WAIT_SECONDS)


@contextmanager
def holding_off_lock_runner(scheduler: TableStreamScheduler) -> Iterator[None]:
    """Keep the scheduler's off-lock runner busy for the block, then run what it posted.

    A stream closed inside the block has posted its end, which has not run
    when the block's later statements do. On exit the runner is freed and the
    block's stream ends have run. The runner thread must already be started
    (a connect starts it).
    """
    runner_free = threading.Event()
    scheduler.off_lock_runner.post(lambda: runner_free.wait(STREAM_END_WAIT_SECONDS))
    try:
        yield
    finally:
        runner_free.set()
    wait_for_stream_ends(scheduler)


class RecordingTableStreamScheduler:
    """A ``TableStreamScheduler`` that hands out tokens and records each end.

    Ends run on its real off-lock runner, so a test drains the runner before it
    reads ``ended``. Shut it down when the test ends; that closes its runner for good.
    """

    def __init__(self, token: str = "token") -> None:
        self.off_lock_runner = OffLockRunner(
            thread_name="test-table-stream-off-lock", label="Table stream end"
        )
        self._token = token
        self.begun: list[object] = []
        self.ended: list[tuple[object, str]] = []

    def begin_scope(self, scope: object) -> str:
        self.begun.append(scope)
        return self._token

    def end_table_stream(self, scope: object, stream_token: str, /) -> None:
        self.ended.append((scope, stream_token))

    def shutdown(self) -> None:
        self.off_lock_runner.close()


@dataclass(frozen=True)
class IdleStream:
    """An idle table stream opened through the production connect, past its open event.

    Closing ``stream`` runs the connect ``finally``, which posts the stream's end
    to the scheduler's off-lock runner.
    """

    stream: Generator[dict[str, object]]
    stream_token: str


def connect_idle_stream[ScopeT](
    scheduler: TableStreamScheduler[ScopeT],
    scope: ScopeT,
    policy: IdleConnectPolicy | None = None,
) -> IdleStream:
    """Open an idle stream at ``scope`` through ``iter_table_stream_connect_with_scope``."""
    connect_policy = IdleConnectPolicy() if policy is None else policy
    stream_tokens: list[str] = []

    def policy_factory(stream_token: str) -> IdleConnectPolicy:
        stream_tokens.append(stream_token)
        return connect_policy

    stream = iter_table_stream_connect_with_scope(
        scheduler=scheduler, scope=scope, policy_factory=policy_factory, player_ids=()
    )
    assert next(stream) == {"type": "open"}
    return IdleStream(stream=stream, stream_token=stream_tokens[0])


class IdleConnectPolicy:
    """A connect policy with no preamble and no players: the stream opens and idles.

    Records ``attach`` and ``detach``; ``detach`` raises when built with
    ``detach_error``.
    """

    def __init__(self, *, detach_error: BaseException | None = None) -> None:
        self.attached = False
        self.detached = False
        self._detach_error = detach_error
        self._wake = threading.Event()

    def preamble_events(self) -> tuple[dict[str, object], ...]:
        return ({"type": "open"},)

    def attach(self) -> None:
        self.attached = True

    def detach(self) -> None:
        self.detached = True
        if self._detach_error is not None:
            raise self._detach_error

    def owns_table_stream(self) -> bool:
        return True

    def resolve_admission(self, player_id: int) -> object:
        raise AssertionError("an idle stream admits no player")

    def dispatch_admission(self, player_id: int, admission: object) -> AdmissionDispatch[object]:
        raise AssertionError("an idle stream admits no player")

    def current_scheduled_rows(self) -> tuple[object, ...]:
        return ()

    def begin_connect_attempt(self, player_id: int) -> AdmissionAttempt | None:
        raise AssertionError("an idle stream admits no player")

    def install_connect_dispatch(
        self, attempt: AdmissionAttempt, dispatch: AdmissionDispatch[object]
    ) -> bool:
        raise AssertionError("an idle stream admits no player")

    def run_admission_submit(
        self, attempt: AdmissionAttempt, dispatch: AdmissionDispatch[object]
    ) -> None:
        raise AssertionError("an idle stream admits no player")

    def drain_pending_wire_events(self) -> list[dict[str, object]]:
        return []

    def wake_multiplex(self) -> threading.Event:
        return self._wake

    def multiplex_event_to_wire_events(
        self, row: object, raw_event: object
    ) -> Iterator[dict[str, object]]:
        return iter(())

    def tag_event(self, event: dict[str, object], player_id: int) -> dict[str, object]:
        return event

    def terminal_types(self) -> frozenset[str]:
        return frozenset()


@pytest.fixture
def parsed_mine_stock_asset() -> None:
    """Parse the standard mine-stock asset before any timed wait.

    The first scores solve in a process parses that multi-megabyte YAML, which can
    take longer than a test waits for a stream event. The parse is cached for the
    process, so a test that ran earlier is not the one that pays for it.
    """
    load_mine_stock_for_category(GameCategory.STANDARD)


@pytest.fixture
def make_recording_table_stream_scheduler() -> Iterator[
    Callable[[str], RecordingTableStreamScheduler]
]:
    """Build ``RecordingTableStreamScheduler``s that are shut down when the test ends."""
    built: list[RecordingTableStreamScheduler] = []

    def make(token: str = "token") -> RecordingTableStreamScheduler:
        scheduler = RecordingTableStreamScheduler(token)
        built.append(scheduler)
        return scheduler

    yield make
    for scheduler in built:
        scheduler.shutdown()
