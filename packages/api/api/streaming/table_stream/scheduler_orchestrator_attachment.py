"""Scheduler-lifetime orchestrator callbacks for one table-stream scheduler.

Fleet and scores both attach to the process orchestrator the same way: one
scope-outcome listener, plus an optional dispatch gate, registered once per
live orchestrator. Stream begin, preempt, and end only mutate scheduler maps.
They do not register or unregister these callbacks. A table stream's end runs
on its scheduler's off-lock runner, never in the connect generator's
``finally``, which may run on a thread that already holds the orchestrator
condition.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from api.compute.orchestrator_background_lane import BACKGROUND_LANE_TEARDOWN_WAIT_SECONDS
from api.compute.orchestrator_observers import NodeDispatchGate, ScopeOutcomeListener

if TYPE_CHECKING:
    from api.compute.orchestrator import ComputeOrchestrator

logger = logging.getLogger(__name__)


class SchedulerOrchestratorAttachment:
    """One listener and optional gate for the life of a table-stream scheduler.

    ``ensure_registered`` takes the orchestrator condition on first use for the
    current process orchestrator. Call it outside the scheduler lock, and not
    from a caller that already holds that condition. ``registered_orchestrator``
    reads the registration without registering. ``drain_background_lane``
    waits for that orchestrator's lane, and ``shutdown`` unregisters both
    callbacks.
    """

    def __init__(
        self,
        *,
        on_scope_outcome: ScopeOutcomeListener,
        dispatch_gate: NodeDispatchGate | None = None,
    ) -> None:
        self._on_scope_outcome = on_scope_outcome
        self._dispatch_gate = dispatch_gate
        self._init_lock = threading.Lock()
        self._orchestrator: ComputeOrchestrator | None = None
        self._unregister_listener: Callable[[], None] | None = None
        self._unregister_gate: Callable[[], None] | None = None

    def ensure_registered(self) -> ComputeOrchestrator:
        """Register callbacks on the current process orchestrator, once, and return it."""
        from api.compute.runtime import get_compute_orchestrator

        orchestrator = get_compute_orchestrator()
        if self._callbacks_current(orchestrator):
            return orchestrator
        with self._init_lock:
            orchestrator = get_compute_orchestrator()
            if self._orchestrator is not orchestrator:
                # The previous singleton was replaced (test reset). Its callbacks
                # died with it; register on the live orchestrator.
                self._unregister_listener = None
                self._unregister_gate = None
                self._orchestrator = orchestrator
            if self._callbacks_current(orchestrator):
                return orchestrator
            observers = orchestrator.observers
            if self._unregister_listener is None:
                self._unregister_listener = observers.register_scope_outcome_listener(
                    self._on_scope_outcome
                )
            if self._dispatch_gate is not None and self._unregister_gate is None:
                self._unregister_gate = observers.register_dispatch_gate(self._dispatch_gate)
            return orchestrator

    def registered_orchestrator(self) -> ComputeOrchestrator | None:
        """Return the process orchestrator these callbacks are registered on, if any.

        Read-only: it never registers callbacks and never creates the process
        orchestrator. None before the first ``ensure_registered``, after
        ``shutdown``, and after the process orchestrator was replaced (a test
        reset) until the next ``ensure_registered``.
        """
        from api.compute.runtime import peek_compute_orchestrator

        orchestrator = peek_compute_orchestrator()
        if orchestrator is None or not self._callbacks_current(orchestrator):
            return None
        return orchestrator

    def _callbacks_current(self, orchestrator: ComputeOrchestrator) -> bool:
        if self._orchestrator is not orchestrator or self._unregister_listener is None:
            return False
        return self._dispatch_gate is None or self._unregister_gate is not None

    def drain_background_lane(self) -> None:
        """Wait for the registered orchestrator's background lane to go idle.

        A scheduler's teardown calls this after closing its own off-lock
        runner and before ``shutdown``, so lane work posted until then,
        including what the runner's last stream ends posted, runs while the
        scheduler's callbacks are still registered. Does
        nothing when no orchestrator is registered, and never creates one. A
        lane that stays busy past the wait is logged, and teardown goes on.
        Call holding no lock lane work takes.
        """
        orchestrator = self.registered_orchestrator()
        if orchestrator is None:
            return
        if not orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_TEARDOWN_WAIT_SECONDS):
            logger.warning(
                "compute background lane still busy %.1fs into a table-stream scheduler "
                "teardown; teardown goes on",
                BACKGROUND_LANE_TEARDOWN_WAIT_SECONDS,
            )

    def shutdown(self) -> None:
        """Unregister callbacks. Caller must not hold the scheduler lock."""
        with self._init_lock:
            unregister_listener = self._unregister_listener
            unregister_gate = self._unregister_gate
            self._unregister_listener = None
            self._unregister_gate = None
            self._orchestrator = None
        if unregister_listener is not None:
            unregister_listener()
        if unregister_gate is not None:
            unregister_gate()
