"""Tests for the worker pool's tracking of remote futures."""

from __future__ import annotations

from concurrent.futures import Future
from unittest.mock import MagicMock

import pytest
from api.compute.pools import BandedWorkItem, ComputeWorkerPool, PoolWorkItem
from api.compute.profile import REMOTE_COMPUTE_BACKENDS
from api.compute.remote_futures import (
    classify_future_state,
    future_exception_type,
)
from api.compute.scope import ComputeScope
from api.compute.wire import StepResult

from tests.compute_pool_test_helpers import prebuilt_wire_step_work


def _scope() -> ComputeScope:
    return ComputeScope(
        analytic_id="fleet",
        game_id=628580,
        perspective=11,
        turn=5,
        player_id=3,
    )


def test_classify_future_state_pending_running_done_cancelled():
    pending: Future[object] = Future()
    assert classify_future_state(pending) == "pending"

    running: Future[object] = Future()
    running.set_running_or_notify_cancel()
    assert classify_future_state(running) == "running"

    done: Future[object] = Future()
    done.set_result({"ok": True})
    assert classify_future_state(done) == "done"
    assert future_exception_type(done) is None

    failed: Future[object] = Future()
    failed.set_exception(RuntimeError("boom"))
    assert classify_future_state(failed) == "done"
    assert future_exception_type(failed) == "RuntimeError"

    cancelled: Future[object] = Future()
    cancelled.cancel()
    assert classify_future_state(cancelled) == "cancelled"


@pytest.mark.parametrize("backend", REMOTE_COMPUTE_BACKENDS)
def test_pool_submits_remote_work_to_its_backend_executor_and_clears_after_done(backend):
    """The work's backend picks the executor; submit retains the Future until done."""
    pool = ComputeWorkerPool(worker_count=0)
    try:
        orch = MagicMock()
        orch_id = pool.register(orch)
        pending: Future[object] = Future()
        executors = {remote_backend: MagicMock() for remote_backend in REMOTE_COMPUTE_BACKENDS}
        executors[backend].submit.return_value = pending

        item = PoolWorkItem(
            orchestrator_id=orch_id,
            scope=_scope(),
            execution_generation=0,
            step_kind="materialization_leg",
            backend=backend,
            step_index=0,
            work=prebuilt_wire_step_work(
                backend,
                {"x": 1},
                lambda _job: StepResult(outcome="complete", payload={"ok": True}),
            ),
        )
        pool._interpreter_executor = executors["interpreter"]  # type: ignore[assignment]
        pool._process_executor = executors["process"]  # type: ignore[assignment]
        pool._execute_item(BandedWorkItem(item=item, priority_band="stream_attached"))

        for remote_backend, executor in executors.items():
            assert executor.submit.called == (remote_backend == backend)
        records = pool.snapshot_remote_futures()
        assert len(records) == 1
        assert records[0].future is pending
        assert records[0].backend == backend
        assert records[0].priority_band == "stream_attached"
        assert classify_future_state(pending) == "pending"

        pending.set_result(StepResult(outcome="complete", payload={"ok": True}))
        assert pool.snapshot_remote_futures() == ()
        orch.complete_pool_step.assert_called_once()
    finally:
        pool.shutdown(wait_for_interpreters=False)


def test_remote_future_unregister_does_not_take_pool_condition_under_controller():
    """Done-callback unregister must not ABBA with on_dequeued (pool→controller).

    Worker holds the pool condition and waits to take the controller lock; the done
    callback holds the controller lock and then unregisters. Unregister must not
    need the pool condition or those two threads deadlock.
    """
    import threading

    pool = ComputeWorkerPool(worker_count=0)
    controller_lock = threading.Lock()
    worker_holds_pool = threading.Event()
    callback_holds_controller = threading.Event()
    done_finished = threading.Event()
    worker_finished = threading.Event()

    try:
        item = PoolWorkItem(
            orchestrator_id=0,
            scope=_scope(),
            execution_generation=0,
            step_kind="materialization_leg",
            backend="interpreter",
            step_index=0,
            work=prebuilt_wire_step_work(
                "interpreter",
                {"x": 1},
                lambda _job: StepResult(outcome="complete", payload={"ok": True}),
            ),
        )
        future: Future[object] = Future()
        pool._register_remote_future(
            BandedWorkItem(item=item, priority_band="background"),
            "interpreter",
            future,
        )

        def worker_holds_pool_then_controller() -> None:
            with pool._condition:
                worker_holds_pool.set()
                assert callback_holds_controller.wait(timeout=5.0)
                with controller_lock:
                    pass
            worker_finished.set()

        def done_callback_controller_then_unregister() -> None:
            assert worker_holds_pool.wait(timeout=5.0)
            with controller_lock:
                callback_holds_controller.set()
                # Mirrors ``_on_remote_future_done`` finally after notify.
                pool._unregister_remote_future(future)
            done_finished.set()

        worker = threading.Thread(target=worker_holds_pool_then_controller, daemon=True)
        callback = threading.Thread(target=done_callback_controller_then_unregister, daemon=True)
        worker.start()
        callback.start()
        assert done_finished.wait(timeout=2.0), "unregister deadlocked on pool condition"
        assert worker_finished.wait(timeout=2.0), "worker deadlocked on controller lock"
        worker.join(timeout=1.0)
        callback.join(timeout=1.0)
        assert pool.snapshot_remote_futures() == ()
    finally:
        callback_holds_controller.set()
        pool.shutdown(wait_for_interpreters=False)
