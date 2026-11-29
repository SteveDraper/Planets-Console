"""OffLockRunner: posted work runs on its own thread, in order, never inline; close is final."""

from __future__ import annotations

import logging
import threading

import pytest
from api.off_lock_runner import (
    OffLockRunner,
    OffLockRunnerClosedError,
    OffLockRunnerSelfCloseError,
)

from tests.contained_callback_guard import CONTAINMENT_LOGGER, failing_on_contained_callback_errors

WAIT_SECONDS = 2.0
THREAD_NAME = "test-off-lock-runner"
LABEL = "Background lane work"


class _Recorder:
    """Records each item's label and thread, and lets a test wait for a count."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self.labels: list[str] = []
        self.threads: list[threading.Thread] = []

    def item(self, label: str):
        def run() -> None:
            with self._condition:
                self.labels.append(label)
                self.threads.append(threading.current_thread())
                self._condition.notify_all()

        return run

    def wait_for(self, count: int) -> bool:
        with self._condition:
            return self._condition.wait_for(lambda: len(self.labels) >= count, WAIT_SECONDS)


def _runner_thread_alive() -> bool:
    return _live_runner_thread_count() > 0


def _live_runner_thread_count() -> int:
    return sum(1 for thread in threading.enumerate() if thread.name == THREAD_NAME)


def _wait_until(condition) -> bool:
    deadline = threading.Event()
    for _ in range(int(WAIT_SECONDS / 0.01)):
        if condition():
            return True
        deadline.wait(0.01)
    return condition()


@pytest.fixture
def runner():
    runner = OffLockRunner(thread_name=THREAD_NAME, label=LABEL)
    yield runner
    runner.close(timeout=WAIT_SECONDS)


def test_posted_work_runs_in_order_on_the_runner_thread(runner) -> None:
    recorder = _Recorder()
    runner.ensure_started()

    for label in ("a", "b", "c"):
        runner.post(recorder.item(label))

    assert recorder.wait_for(3)
    assert recorder.labels == ["a", "b", "c"]
    assert {thread.name for thread in recorder.threads} == {THREAD_NAME}


def test_work_posted_before_start_is_kept_and_runs_after_start(runner) -> None:
    recorder = _Recorder()
    runner.post(recorder.item("early"))

    assert recorder.labels == []
    runner.ensure_started()

    assert recorder.wait_for(1)
    assert recorder.labels == ["early"]


def test_post_returns_while_the_caller_holds_a_lock_the_work_needs(runner) -> None:
    lock = threading.Lock()
    recorder = _Recorder()
    item = recorder.item("locked")

    def needs_the_lock() -> None:
        with lock:
            item()

    runner.ensure_started()
    with lock:
        runner.post(needs_the_lock)
        assert recorder.labels == []

    assert recorder.wait_for(1)


def test_drain_waits_for_work_posted_before_it(runner) -> None:
    release = threading.Event()
    recorder = _Recorder()
    runner.ensure_started()
    runner.post(lambda: release.wait(WAIT_SECONDS))
    runner.post(recorder.item("after"))

    assert runner.drain(timeout=0.1) is False
    release.set()

    assert runner.drain(timeout=WAIT_SECONDS) is True
    assert recorder.labels == ["after"]


def test_drain_of_an_idle_never_started_runner_returns_at_once_and_starts_no_thread(
    runner,
) -> None:
    assert runner.drain(timeout=WAIT_SECONDS) is True
    assert _live_runner_thread_count() == 0


def test_drain_runs_work_posted_before_any_start(runner) -> None:
    """A drain that lands between ``post`` and ``ensure_started`` waits for the work."""
    recorder = _Recorder()
    runner.post(recorder.item("posted"))

    assert runner.drain(timeout=WAIT_SECONDS) is True
    assert recorder.labels == ["posted"]


def test_drain_on_the_runner_thread_returns_false_at_once(runner) -> None:
    outcomes: list[bool] = []
    runner.ensure_started()

    runner.post(lambda: outcomes.append(runner.drain(timeout=WAIT_SECONDS)))

    assert runner.drain(timeout=WAIT_SECONDS) is True
    assert outcomes == [False]


def test_an_item_that_raises_is_logged_and_the_next_one_runs(runner, caplog) -> None:
    recorder = _Recorder()
    runner.ensure_started()

    def raises() -> None:
        raise RuntimeError("item failed")

    with caplog.at_level(logging.ERROR):
        runner.post(raises)
        runner.post(recorder.item("next"))
        assert recorder.wait_for(1)

    assert any("item failed" in record.getMessage() or record.exc_info for record in caplog.records)


def _end_the_thread_with_one_item_queued(runner: OffLockRunner, recorder: _Recorder) -> None:
    """Kill the runner thread with a ``BaseException`` while a ``"kept"`` item waits behind it."""
    blocked = threading.Event()
    runner.ensure_started()

    def interrupt() -> None:
        blocked.wait(WAIT_SECONDS)
        raise KeyboardInterrupt

    runner.post(interrupt)
    runner.post(recorder.item("kept"))
    blocked.set()
    assert _wait_until(lambda: not _runner_thread_alive())
    assert recorder.labels == []


def test_a_base_exception_ends_the_thread_and_the_backlog_resumes_on_the_next_start(
    runner, caplog
) -> None:
    recorder = _Recorder()

    with caplog.at_level(logging.ERROR):
        _end_the_thread_with_one_item_queued(runner, recorder)

    assert caplog.records
    runner.ensure_started()

    assert recorder.wait_for(1)
    assert recorder.labels == ["kept"]


def test_drain_resumes_a_backlog_left_by_a_base_exception(runner, caplog) -> None:
    recorder = _Recorder()
    with caplog.at_level(logging.ERROR):
        _end_the_thread_with_one_item_queued(runner, recorder)

    assert runner.drain(timeout=WAIT_SECONDS) is True
    assert recorder.labels == ["kept"]


def test_drain_waits_for_work_posted_by_a_pending_item(runner) -> None:
    release = threading.Event()
    recorder = _Recorder()

    def posts_a_follow_up() -> None:
        release.wait(WAIT_SECONDS)
        runner.post(recorder.item("follow-up"))

    runner.ensure_started()
    runner.post(posts_a_follow_up)

    assert runner.drain(timeout=0.05) is False
    release.set()

    assert runner.drain(timeout=WAIT_SECONDS) is True
    assert recorder.labels == ["follow-up"]


def test_an_item_lost_to_a_base_exception_is_no_longer_pending(runner, caplog) -> None:
    runner.ensure_started()

    def interrupt() -> None:
        raise KeyboardInterrupt

    with caplog.at_level(logging.ERROR):
        runner.post(interrupt)
        assert _wait_until(lambda: not _runner_thread_alive())

    assert runner.drain(timeout=WAIT_SECONDS) is True


def test_close_runs_items_posted_by_items_then_stops(runner) -> None:
    recorder = _Recorder()

    def posts_a_chain() -> None:
        recorder.item("first")()
        runner.post(lambda: runner.post(recorder.item("third")))
        runner.post(recorder.item("second"))

    runner.ensure_started()
    runner.post(posts_a_chain)

    runner.close(timeout=WAIT_SECONDS)

    assert recorder.labels == ["first", "second", "third"]
    assert not _runner_thread_alive()


def test_close_starts_a_thread_to_run_work_posted_before_any_start() -> None:
    runner = OffLockRunner(thread_name=THREAD_NAME, label=LABEL)
    recorder = _Recorder()
    runner.post(recorder.item("early"))

    runner.close(timeout=WAIT_SECONDS)

    assert recorder.labels == ["early"]
    assert not _runner_thread_alive()


def test_close_of_an_idle_never_started_runner_starts_no_thread() -> None:
    runner = OffLockRunner(thread_name=THREAD_NAME, label=LABEL)

    runner.close(timeout=WAIT_SECONDS)

    assert _live_runner_thread_count() == 0
    assert runner.drain(timeout=WAIT_SECONDS) is True


@pytest.mark.allows_contained_callback_errors
def test_a_post_after_close_is_refused_through_containment_under_the_runner_label(
    runner, caplog
) -> None:
    recorder = _Recorder()
    runner.ensure_started()
    runner.close(timeout=WAIT_SECONDS)

    with caplog.at_level(logging.ERROR, logger=CONTAINMENT_LOGGER):
        runner.post(recorder.item("refused"))

    [record] = [r for r in caplog.records if r.name == CONTAINMENT_LOGGER]
    assert LABEL in record.getMessage()
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], OffLockRunnerClosedError)
    assert runner.drain(timeout=WAIT_SECONDS) is True
    assert recorder.labels == []


@pytest.mark.allows_contained_callback_errors
def test_a_refused_post_fails_the_contained_callback_guard(runner) -> None:
    runner.close(timeout=WAIT_SECONDS)

    with pytest.raises(pytest.fail.Exception, match="contained callback failure"):
        with failing_on_contained_callback_errors():
            runner.post(lambda: None)


@pytest.mark.allows_contained_callback_errors
def test_a_closed_runner_never_restarts(runner) -> None:
    recorder = _Recorder()
    runner.ensure_started()
    runner.close(timeout=WAIT_SECONDS)

    runner.ensure_started()
    runner.post(recorder.item("after-close"))
    runner.ensure_started()

    assert _live_runner_thread_count() == 0
    assert recorder.labels == []


@pytest.mark.allows_contained_callback_errors
def test_a_timed_out_close_warns_and_stays_closed(runner, caplog) -> None:
    release = threading.Event()
    recorder = _Recorder()
    runner.ensure_started()
    runner.post(lambda: release.wait(WAIT_SECONDS))
    runner.post(recorder.item("accepted-before-close"))

    with caplog.at_level(logging.WARNING):
        runner.close(timeout=0.05)

    assert any(record.levelno == logging.WARNING for record in caplog.records)
    assert _runner_thread_alive()
    runner.post(recorder.item("refused"))

    release.set()
    assert _wait_until(lambda: not _runner_thread_alive())
    runner.ensure_started()
    assert _live_runner_thread_count() == 0
    assert recorder.labels == ["accepted-before-close"]


def test_close_again_does_nothing(runner) -> None:
    runner.ensure_started()
    runner.close(timeout=WAIT_SECONDS)

    runner.close(timeout=WAIT_SECONDS)

    assert not _runner_thread_alive()


def test_close_on_the_runner_thread_raises_and_leaves_the_runner_open(runner, caplog) -> None:
    recorder = _Recorder()
    raised: list[BaseException] = []

    def close_from_posted_work() -> None:
        try:
            runner.close(timeout=WAIT_SECONDS)
        except OffLockRunnerSelfCloseError as error:
            raised.append(error)

    runner.ensure_started()
    runner.post(close_from_posted_work)
    runner.post(recorder.item("still-open"))

    assert recorder.wait_for(1)
    assert len(raised) == 1
    assert _runner_thread_alive()
