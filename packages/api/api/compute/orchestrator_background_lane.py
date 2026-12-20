"""The orchestrator's background lane, for ComputeOrchestrator.

One serial daemon thread per orchestrator (an ``OffLockRunner``) runs work
handed off the thread that reached it. ``run_in_background_lane`` is the one
way to post there; its docstring states the rule for what must, and where a
Planets.nu turn fetch may run. ``run_deferring_turn_fetch`` retries a submit
there when its chain fill may not fetch on the caller.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING

from api.callback_containment import ContainmentLabel, run_contained
from api.compute.errors import ChainFillDeferredError
from api.compute.scope import format_compute_scope_key
from api.off_lock_runner import OffLockRunner

if TYPE_CHECKING:
    from api.compute.orchestrator import ComputeOrchestrator
    from api.compute.orchestrator_state import ComputeRequest

BACKGROUND_LANE_THREAD_NAME = "compute-background-lane"
BACKGROUND_LANE_LABEL: ContainmentLabel = "Background lane work"
# How long a teardown waits for the lane's backlog before going on.
BACKGROUND_LANE_TEARDOWN_WAIT_SECONDS = 5.0

logger = logging.getLogger(__name__)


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

        This is where the turn-fetch rule lives. A chain fill may fetch
        Planets.nu turns only on a top-level lane item, on an on-walk thread
        or inside a blocking ensure's prepares (the last two under
        ``permit_turn_fetch``), and never inside a drain or a step, even one
        nested under any of those. Anywhere else the fill raises
        ``ChainFillDeferredError`` before it registers anything, and a
        non-waiting submit retries on the lane through
        ``run_deferring_turn_fetch``.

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

        Opening-turn fetches follow a stricter rule: one runs inline only on a
        top-level lane item or under ``permit_opening_turn_fetch``, never in a
        drain or a step, and anywhere else it is posted here
        (``post_opening_turn_fetch``).
        """
        self._schedule_lane_post(work, on_refused=None)

    def run_deferring_turn_fetch(
        self: ComputeOrchestrator,
        attempt: Callable[[], None],
        *,
        on_deferred_failure: Callable[[Exception], None],
    ) -> None:
        """Run ``attempt``; when its chain fill may not fetch here, run it again on the lane.

        ``attempt`` is a caller's whole submit closure, liveness checks and
        follow-ups included, submitting on this orchestrator. Only
        ``ChainFillDeferredError`` is caught: it is raised before anything is
        registered, so the lane run is the attempt's only submit. Any other
        error propagates to the caller. On the lane the attempt runs as a
        top-level item, where the fill may fetch, and any ``Exception`` it
        raises goes to ``on_deferred_failure``, contained under the lane's
        label. On a top-level lane item the first run is already permitted, so
        it never defers. An attempt never catches ``ChainFillDeferredError``
        itself.
        """
        try:
            attempt()
        except ChainFillDeferredError:
            self.run_in_background_lane(
                partial(_run_deferred_attempt, attempt, on_deferred_failure)
            )

    def submit_deferring_turn_fetch(self: ComputeOrchestrator, request: ComputeRequest) -> None:
        """Submit ``request``, for a caller no row shows, without waiting.

        The submit runs through ``run_deferring_turn_fetch``: on this thread,
        or on the lane when its chain fill must fetch turns this thread may
        not, where a failure is logged (``log_deferred_submit_failure``).
        """
        self.run_deferring_turn_fetch(
            partial(self.submit, request),
            on_deferred_failure=partial(log_deferred_submit_failure, request),
        )

    @contextmanager
    def permit_turn_fetch(self: ComputeOrchestrator) -> Iterator[None]:
        """Let chain fills on this thread fetch Planets.nu turns for the ``with`` block.

        Sanctioned callers are on-walk submit threads and tests. A request
        thread, a drain or a step must not take it: non-waiting submits defer
        to the lane through ``run_deferring_turn_fetch``. Inside a drain or a
        step the permit does not apply.
        """
        with self._observers.permit_turn_fetch():
            yield

    @contextmanager
    def permit_opening_turn_fetch(self: ComputeOrchestrator) -> Iterator[None]:
        """Let opening-turn fetches on this thread run inline for the ``with`` block.

        Only on-walk submit threads (``on_walk_live``) and tests take it, beside
        ``permit_turn_fetch``. Inside a drain or a step it does not apply.
        """
        with self._observers.permit_opening_turn_fetch():
            yield

    def may_fetch_opening_turn(self: ComputeOrchestrator) -> bool:
        """Whether an opening-turn fetch may run inline on this thread."""
        return self._observers.may_fetch_opening_turn()

    def post_opening_turn_fetch(
        self: ComputeOrchestrator,
        fetch: Callable[[], None],
        *,
        on_not_run: Callable[[], None],
    ) -> None:
        """Post ``fetch`` to the lane once no root plan is open on this thread.

        The post goes through ``run_after_root_plans``, so nothing drains while
        the root plan is open. ``on_not_run`` runs instead of ``fetch`` when the
        root-plan block drops the held post or the closed lane refuses it.
        """
        self._observers.run_after_root_plans(
            partial(self._schedule_lane_post, fetch, on_refused=on_not_run),
            on_dropped=on_not_run,
        )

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

    def _schedule_lane_post(
        self: ComputeOrchestrator,
        work: Callable[[], None],
        *,
        on_refused: Callable[[], None] | None,
    ) -> None:
        """Queue the post of ``work`` as a post-lock callback, then drain.

        ``on_refused``, when given, runs where a closed lane refuses the post.
        """
        with self._condition:
            self._observers.schedule_post_lock(
                partial(self._post_to_background_lane, work, on_refused)
            )
        self._observers.drain_post_lock_callbacks()

    def _post_to_background_lane(
        self: ComputeOrchestrator,
        work: Callable[[], None],
        on_refused: Callable[[], None] | None,
    ) -> None:
        """Post ``work`` and start the lane thread; runs as a post-lock callback, no lock held."""
        self._background_lane.post(
            partial(self._run_background_lane_item, work), on_refused=on_refused
        )
        self._background_lane.ensure_started()

    def _run_background_lane_item(self: ComputeOrchestrator, work: Callable[[], None]) -> None:
        with self._observers.running_background_lane_item():
            run_contained(work, BACKGROUND_LANE_LABEL)


def _run_deferred_attempt(
    attempt: Callable[[], None],
    on_deferred_failure: Callable[[Exception], None],
) -> None:
    """Run a deferred ``attempt`` on the lane; hand any failure to ``on_deferred_failure``."""
    try:
        attempt()
    except Exception as error:
        on_deferred_failure(error)


def log_deferred_submit_failure(request: ComputeRequest, error: Exception) -> None:
    """Log ``request``'s submit failure on the lane, for a deferred submit no row shows.

    The failure route of callers that only log: ``submit_deferring_turn_fetch``
    binds it to its request, and ``_submit_dependencies`` passes it the
    request whose submit raised.
    """
    logger.error(
        "Deferred submit for %s failed on the compute background lane",
        format_compute_scope_key(request.scope),
        exc_info=error,
    )
