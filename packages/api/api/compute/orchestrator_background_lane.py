"""The orchestrator's background lane, for ComputeOrchestrator.

One serial daemon thread per orchestrator (an ``OffLockRunner``) runs work
handed off the thread that reached it. ``run_in_background_lane`` is the one
way to post there; its docstring states the rule for what must.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from api.callback_containment import ContainmentLabel, run_contained
from api.off_lock_runner import OffLockRunner

if TYPE_CHECKING:
    from api.compute.orchestrator import ComputeOrchestrator

BACKGROUND_LANE_THREAD_NAME = "compute-background-lane"
BACKGROUND_LANE_LABEL: ContainmentLabel = "Background lane work"
# How long a teardown waits for the lane's backlog before going on.
BACKGROUND_LANE_TEARDOWN_WAIT_SECONDS = 5.0


def new_background_lane() -> OffLockRunner:
    """Build an orchestrator's lane runner; its thread starts with the first post."""
    return OffLockRunner(thread_name=BACKGROUND_LANE_THREAD_NAME, label=BACKGROUND_LANE_LABEL)


class OrchestratorBackgroundLaneMixin:
    """Post work to the background lane, wait for it to go idle, and close it."""

    def run_in_background_lane(self: ComputeOrchestrator, work: Callable[[], None]) -> None:
        """Run ``work`` on this orchestrator's background lane, after the callbacks queued so far.

        Re-admission or inline hand-off reached from a request thread, a pool
        worker or a post-lock drain runs on the lane, so its submit, and any
        Planets.nu fetch that submit's chain fill makes, never runs on that
        thread.

        The post is queued as a post-lock callback, then this drains, or
        leaves it to the drain already active on this thread. So ``work`` is
        posted only once every callback queued before it has run. The lane
        is serial: items run one at a time in post order, each through
        ``run_contained`` under ``BACKGROUND_LANE_LABEL``, so a failure is
        logged and the next item runs. This never waits on the lane; outside
        a drain it may run the shared post-lock queue on the caller, as
        ``drain_post_lock_callbacks`` does.

        The lane is a no-wait context: a blocking wait there
        (``ComputeHandle.wait``, ``ensure_scope(s)``, ``run_until_idle``)
        raises ``NestedBlockingWaitError``, since it could wait on an item
        queued behind itself. After ``close_background_lane`` the post is
        refused, as a contained failure under the same label.
        """
        with self._condition:
            self._observers.schedule_post_lock(partial(self._post_to_background_lane, work))
        self._observers.drain_post_lock_callbacks()

    def drain_background_lane(self: ComputeOrchestrator, timeout: float) -> bool:
        """Wait up to ``timeout`` until no lane item is pending; return whether it went idle.

        Items posted by pending items count as pending too. A post still queued as a
        post-lock callback (a ``run_in_background_lane`` reached inside another thread's
        active drain) is not counted until that callback posts it. Called on the lane itself
        it returns False at once, since the lane cannot wait on its own queue.
        """
        return self._background_lane.drain(timeout)

    def close_background_lane(self: ComputeOrchestrator, timeout: float) -> None:
        """Run the lane's backlog, then refuse every later post and stop its thread for good.

        Waits up to ``timeout``; past it the lane is closed all the same and
        a warning is logged (``OffLockRunner.close``). Call holding no lock
        lane work takes.
        """
        self._background_lane.close(timeout=timeout)

    def _post_to_background_lane(self: ComputeOrchestrator, work: Callable[[], None]) -> None:
        """Post ``work`` and start the lane thread; runs as a post-lock callback, no lock held."""
        self._background_lane.post(partial(self._run_background_lane_item, work))
        self._background_lane.ensure_started()

    def _run_background_lane_item(self: ComputeOrchestrator, work: Callable[[], None]) -> None:
        with self._observers.running_background_lane_item():
            run_contained(work, BACKGROUND_LANE_LABEL)
