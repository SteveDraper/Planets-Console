"""Run posted work on a dedicated thread, posting from any context.

A table stream's connect ``finally`` can run while its generator is finalized:
by the cycle collector, or when its last reference drops, on whatever thread
that happens. That thread may already hold any lock the stream's teardown
takes, so the ``finally`` must not take one. It posts the teardown to an
``OffLockRunner`` instead, whose own thread runs it with no lock held.

``post`` is safe in that context: it takes only the runner's own reentrant
lock, held for constant-time bookkeeping and never across posted work, and
puts the item on a ``queue.SimpleQueue``, which is reentrant and never
blocks. Work posted while no runner thread is alive (before the first start,
or after the thread died) stays queued and runs once a thread is started:
by ``ensure_started``, or by a ``drain`` or ``close`` that finds work pending.

A runner counts its pending items: posted and not yet finished. An item that
posts another keeps the count above zero, so ``drain`` and ``close`` wait
for the work it posted as well as for the item itself.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from functools import partial

from api.callback_containment import ContainmentLabel, run_contained
from api.errors import CoreAPIError

logger = logging.getLogger(__name__)


class OffLockRunnerClosedError(CoreAPIError):
    """Work was posted to an ``OffLockRunner`` after its ``close``; it never runs."""


class OffLockRunnerSelfCloseError(CoreAPIError):
    """``OffLockRunner.close`` ran on the runner thread, which cannot wait on its own queue."""


class _Stop:
    """Tells the runner thread to exit; posted once, by ``close``."""


_STOP = _Stop()

_Item = Callable[[], None] | _Stop


class OffLockRunner:
    """One daemon thread that runs posted work in post order.

    An item that raises an ``Exception`` is logged and the next item runs. A
    ``BaseException`` ends the thread and is logged once; the item it
    interrupted is lost, the rest of the queue is kept, and the next
    ``ensure_started``, ``drain`` or ``close`` starts a thread that resumes it.

    ``close`` ends the runner for good: it runs the backlog, then refuses every
    later post as a contained failure under the runner's ``label``, and no
    thread starts on it again.
    """

    def __init__(self, *, thread_name: str, label: ContainmentLabel) -> None:
        self._thread_name = thread_name
        self._label: ContainmentLabel = label
        self._items: queue.SimpleQueue[_Item] = queue.SimpleQueue()
        # Reentrant: a generator finalized on a thread inside a runner method can post.
        self._state = threading.Condition(threading.RLock())
        self._pending = 0
        self._is_closed = False
        self._thread: threading.Thread | None = None

    def post(
        self, work: Callable[[], None], *, on_refused: Callable[[], None] | None = None
    ) -> None:
        """Queue ``work`` for the runner thread. Reentrant; never waits on posted work.

        After ``close`` the work is refused: it never runs, and the refusal is
        logged through ``run_contained`` under the runner's label. ``on_refused``,
        when given, then runs on the caller, contained.
        """
        with self._state:
            is_accepted = not self._is_closed
            if is_accepted:
                self._pending += 1
                self._items.put(work)
        if not is_accepted:
            run_contained(partial(self._refuse, work), self._label)
            if on_refused is not None:
                run_contained(on_refused, "Refused off-lock runner work")

    def ensure_started(self) -> None:
        """Start the runner thread unless one is alive or the runner is closed.

        Call holding no lock posted work takes.
        """
        with self._state:
            if not self._is_closed:
                self._start_thread_locked()

    def drain(self, timeout: float) -> bool:
        """Wait up to ``timeout`` until no item is pending, including items posted by items.

        Returns whether the runner went idle. Work pending with no live runner
        thread starts one, unless the runner is closed. Called on the runner
        thread itself it returns False at once, since that thread cannot wait
        on its own queue. Call holding no lock posted work takes.
        """
        with self._state:
            if self._thread is threading.current_thread():
                return False
            return self._wait_until_idle_locked(timeout)

    def close(self, *, timeout: float = 1.0) -> None:
        """Run every pending item, then refuse later posts and stop the thread for good.

        Waits up to ``timeout`` in all for the runner to go idle and its thread
        to exit, starting a thread first when work is pending and none is alive.
        The runner is closed the moment it is idle, so no post slips in between.
        On timeout it is closed all the same and a warning is logged: items
        already accepted still run, and a blocked item keeps its thread until it
        returns. Does nothing on a closed runner. Raises
        ``OffLockRunnerSelfCloseError`` on the runner thread.
        """
        if self._thread is threading.current_thread():
            raise OffLockRunnerSelfCloseError(
                f"{self._thread_name} cannot close itself from posted work"
            )
        deadline = time.monotonic() + timeout
        with self._state:
            if self._is_closed:
                return
            is_idle = self._wait_until_idle_locked(timeout)
            if self._is_closed:
                return
            self._is_closed = True
            self._items.put(_STOP)
            thread = self._thread
        if thread is not None:
            thread.join(max(0.0, deadline - time.monotonic()))
        if not is_idle or (thread is not None and thread.is_alive()):
            logger.warning(
                "%s still running %.1fs after close; it is closed, and stops once its backlog runs",
                self._thread_name,
                timeout,
            )

    def _wait_until_idle_locked(self, timeout: float) -> bool:
        if self._pending and not self._is_closed:
            self._start_thread_locked()
        return self._state.wait_for(lambda: self._pending == 0, timeout)

    def _start_thread_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        thread = threading.Thread(target=self._run, name=self._thread_name, daemon=True)
        self._thread = thread
        thread.start()

    def _refuse(self, work: Callable[[], None]) -> None:
        raise OffLockRunnerClosedError(f"{self._thread_name} is closed; refused {work!r}")

    def _run(self) -> None:
        try:
            while True:
                item = self._items.get()
                if isinstance(item, _Stop):
                    return
                try:
                    item()
                except Exception:
                    logger.exception(
                        "%s work %r failed; running the next item", self._thread_name, item
                    )
                finally:
                    self._finish_item()
        except BaseException:
            logger.exception(
                "%s thread stopped unexpectedly; a later start, drain or close resumes the queue",
                self._thread_name,
            )

    def _finish_item(self) -> None:
        with self._state:
            self._pending -= 1
            if self._pending == 0:
                self._state.notify_all()
