"""Stream claim, end, detach and cancel for the scores inference row scheduler.

A stream detaches its own rows when it ends (``end_table_stream``, which runs
``detach_inference_stream`` and then releases pause).
``begin_scope`` never detaches a run; it resets only stream-owned state and
releases the work global pause held.
``cancel_run`` is the explicit cancel path (lifecycle CANCEL, then abort);
``cancel_run_queued`` is the same cancel with the abort's listeners left queued.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.compute.errors import ComputeScopeAbortedError
from api.compute.orchestrator import ComputeOrchestrator
from api.compute.scope import ComputeScope
from api.streaming.table_stream.row_run_lifecycle import RowLifecycleOp

if TYPE_CHECKING:
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
    from api.analytics.military_score_inference.row_run import RowRun
    from api.analytics.scores.row_lifecycle import CancelledRowRun

# Shared abort detail so scope-outcome listeners can ignore intentional cancels
# (must not deliver RowFailed / orphan terminals to an open multiplex).
SCORES_ROW_RUN_CANCELLED_MESSAGE = "scores inference row run cancelled"


def _row_run_cancelled_error() -> ComputeScopeAbortedError:
    return ComputeScopeAbortedError(SCORES_ROW_RUN_CANCELLED_MESSAGE)


@dataclass
class InferenceStreamOrchestratorBinding:
    """One table-stream's leader context on the process-wide singleton orchestrator."""

    orchestrator: ComputeOrchestrator
    query_context: AnalyticQueryContext


class InferenceStreamTeardownMixin:
    """Claim and end table streams; cancel row runs and abort their orchestrator scopes."""

    def begin_scope(self: InferenceRowScheduler, scope: InferenceStreamScope) -> str:
        """Claim the active table-stream scope and reset stream-owned scheduler state.

        ``begin_scope`` never detaches or cancels a run. A stream detaches its
        own rows when it ends (``end_table_stream``, which the connect
        ``finally`` posts to the off-lock runner), so the replaced stream's
        rows stay ``REGISTERED`` until then and background runs are never
        touched. On a same-scope preempt the new stream registers its own row
        beside the old one; the scope's next ladder stamp hands the ladder to
        the new row and retires the old.

        Under the scheduler lock it resets only stream-owned state. Every
        claim clears global pause. A scope change, including the first claim,
        then drops every stream binding, and a same-scope preempt drops the
        previous stream's binding.

        Clearing pause releases held work. After the lock, the scope-outcome
        listener and the pause gate are registered once per process
        orchestrator, and when pause was set a dispatch pass runs for the
        nodes the gate held. Released work whose stream has gone runs at its
        standing band.
        """
        with self._lock:
            was_paused = self._clear_global_pause_locked()
            token = self._scope_guard.begin_scope_locked(
                scope,
                on_same_scope_preempt=self._drop_preempted_stream_binding_locked,
                on_scope_change=self._stream_bindings.clear,
            )
        self._orchestrator_attachment.ensure_registered()
        if was_paused:
            self._dispatch_after_pause_cleared()
        return token

    def detach_inference_stream(
        self: InferenceRowScheduler,
        scope: InferenceStreamScope,
        *,
        stream_token: str,
    ) -> bool:
        """Detach a table stream's own rows when it ends, without cancelling them.

        This is the only place a stream's rows are detached. In one hold of the
        scheduler lock it ends the stream's ownership of the scope, detaches
        every run that ``stream_token`` owns (a run its ladder stamp names stays
        ``DETACHED`` for a late persist; any other is retired), and drops the
        stream's binding. A run registered for this stream at any point before
        the end is therefore covered, and none registered after it can be. It
        clears global pause, last, when this stream still owned the scope, so
        the closing rows get no ``globalPause=false``, and returns whether it
        did.

        Never calls into the orchestrator, so it is safe on any thread that
        does not hold the scheduler lock. Releasing the work pause held is
        :meth:`end_table_stream`'s job.
        """
        with self._lock:
            owns_scope = self._scope_guard.end_table_stream_locked(scope, stream_token)
            for run_id in self._run_ids_owned_by_locked(stream_token):
                self._remove_run_locked(run_id, op=RowLifecycleOp.DETACH)
            self._release_stream_locked(stream_token)
            return owns_scope and self._clear_global_pause_locked()

    def end_table_stream(
        self: InferenceRowScheduler,
        scope: InferenceStreamScope,
        stream_token: str,
        /,
    ) -> None:
        """End one table stream: detach its rows, then release any work pause held.

        A table stream's connect posts this to the scheduler's off-lock runner,
        whose thread holds no lock, so the release pass runs there. The pass
        commits and submits pool steps on the runner thread; any inline step
        it releases (which may fetch turns) runs on the orchestrator's
        background lane, so it does not delay later stream ends on this
        scheduler. Every end is token-guarded, so a late one is safe.
        """
        if self.detach_inference_stream(scope, stream_token=stream_token):
            self._dispatch_after_pause_cleared()

    def detach_failed_readmit_run(self: InferenceRowScheduler, run_id: str) -> None:
        """Release a run whose stream re-admit failed, without cancelling its work.

        ``DETACH`` retires a run no ladder stamp names, and keeps a stamped one
        ``DETACHED`` for its late persist, so an orphan node that ``submit`` left
        behind can claim the run before or after this. No orchestrator scope is
        aborted.
        """
        with self._lock:
            self._remove_run_locked(run_id, op=RowLifecycleOp.DETACH)

    def cancel_run(self: InferenceRowScheduler, run_id: str) -> None:
        """Cancel one row run and abort its orchestrator scope when no sibling remains.

        Unlike a stream's end (``end_table_stream``), which only detaches
        its rows without cancelling solve work, cancel applies
        :func:`~api.analytics.scores.row_lifecycle.apply_scores_row_lifecycle`
        for ``RowLifecycleOp.CANCEL`` (shell drop + stream CANCELED +
        token) then aborts in-flight orchestrator nodes so a later
        ``force_fresh`` submit cannot attach to a still-running node with a
        missing RowRun.

        Two runs can hold one execution generation. A duplicate connect schedule
        force_fresh-attaches to the survivor's running node and caches that
        node's generation. An in-step admit submits nothing and records the
        admitting node's generation for its new run, so it shares that
        generation with any other run at the scope that the node serves.
        Aborting a shared generation fails the DAG node the other run still
        needs, so abort is skipped while another live run still maps to the
        scope. The last remaining cancel still aborts.

        The run leaves ``_runs`` here, so its stream accept, if not yet run,
        submits nothing. A cancel can also land while that submit is still
        running. A node that has claimed the run is then aborted by the claim's
        generation. One that has not is left alone: a replacement run joins it
        and wins its claim.

        The abort reaches the scope-outcome listener, which cancels the run the
        scope's ladder stamp names for that execution. When that was this run,
        its CANCEL already released the stamp and the listener changes nothing;
        a resumable ``DETACHED`` shell the stamp names is cancelled too.

        The abort's listeners are drained before this returns.
        """
        self._cancel_run(run_id, self._abort_orchestrator_scope)

    def cancel_run_queued(self: InferenceRowScheduler, run_id: str) -> None:
        """Cancel one row run as :meth:`cancel_run` does, queuing the abort's listeners.

        The abort runs through
        :meth:`~api.compute.orchestrator.ComputeOrchestrator.queue_scope_abort`,
        which plans, submits and drains nothing, so this is safe inside an open
        root plan. The listeners run at the next drain on any thread.
        """
        self._cancel_run(run_id, self._queue_orchestrator_scope_abort)

    def _cancel_run(
        self: InferenceRowScheduler,
        run_id: str,
        abort: Callable[[ComputeScope, int], None],
    ) -> None:
        """Apply lifecycle CANCEL to ``run_id``; ``abort`` its scope unless a sibling owns it."""
        abort_scope: ComputeScope | None = None
        with self._lock:
            entry = self._runs.get(run_id)
            root_scope = None if entry is None else entry.root_scope
            # The run's execution is known from two records, and never by asking the
            # orchestrator here (ABBA with orch drain paths that take this lock, and
            # with diagnostics snapshot on orch). The generation cached when a submit
            # returns covers a node that has not claimed the run yet. The ladder claim
            # covers a run whose solve started before its submit returned. Generations
            # only grow, so the later one is the run's current execution.
            cached_generation = self._execution_generation_by_run_id.get(run_id)
            # Lifecycle CANCEL (shell + seal + token) before dropping scheduler
            # maps, so a late persist is refused.
            claimed_generation = self._remove_run_locked(run_id, op=RowLifecycleOp.CANCEL)
            abort_generation = max(
                (
                    generation
                    for generation in (cached_generation, claimed_generation)
                    if generation is not None
                ),
                default=None,
            )
            sibling_still_owns_scope = root_scope is not None and bool(
                self._run_ids_at_root_scope_locked(root_scope)
            )
            if not sibling_still_owns_scope:
                abort_scope = root_scope
        # Abort outside the scheduler lock: the abort's node-complete listeners may
        # deliver stream events (controller ``stream_lock``) or call
        # ``owns_table_stream`` (needs this lock). Holding ``_lock`` here ABBA /
        # self-deadlocks with ``reschedule_player`` (stream_lock -> cancel -> abort).
        if abort_scope is not None and abort_generation is not None:
            abort(abort_scope, abort_generation)

    def _drop_preempted_stream_binding_locked(self: InferenceRowScheduler) -> None:
        """Drop the preempted stream's binding. Caller holds ``self._lock``."""
        preempted_token = self._scope_guard.active_table_stream_token
        # The guard preempts only an active stream, and an active stream always has a token.
        assert preempted_token is not None
        self._stream_bindings.pop(preempted_token, None)

    def _release_stream_locked(self: InferenceRowScheduler, stream_token: str) -> None:
        """Drop one stream's binding."""
        self._stream_bindings.pop(stream_token, None)

    def _invalidate_retained_state_locked(self: InferenceRowScheduler) -> None:
        """Drop all stream state and every run, for shutdown or a hard invalidate.

        Clears global pause without a dispatch pass (teardown releases
        nothing), drops every stream binding, detaches every run without
        cancelling it, then clears every stream resolution and every retained
        RowRun shell.
        """
        from api.analytics.scores.tier_row_run_registry import clear_row_runs
        from api.streaming.table_stream.row_stream_resolution_registry import (
            clear_stream_resolutions,
        )

        self._clear_global_pause_locked()
        self._stream_bindings.clear()
        for run_id in list(self._runs):
            self._remove_run_locked(run_id, op=RowLifecycleOp.DETACH)
        clear_stream_resolutions()
        clear_row_runs()

    def _abort_orchestrator_scope(
        self: InferenceRowScheduler,
        root_scope: ComputeScope,
        execution_generation: int,
    ) -> None:
        """Fail in-flight orchestrator work for ``root_scope`` after a row-run cancel.

        Without this, a later ``force_fresh`` submit attaches to the still-running node
        and ``tier_solve`` fails with a missing RowRun after retire.

        Uses :class:`~api.compute.errors.ComputeScopeAbortedError` so dependents on the
        singleton DAG (e.g. fleet) stay ``waiting_deps`` instead of cascading the cancel
        into a user-visible fleet table error.

        Must run without the scheduler lock held (see ``cancel_run``). Always targets the
        process-wide singleton orchestrator (#209). Drains the abort's listeners.
        """
        from api.compute.runtime import get_compute_orchestrator

        get_compute_orchestrator().abort_scope(
            root_scope,
            _row_run_cancelled_error(),
            expected_execution_generation=execution_generation,
        )

    def _queue_orchestrator_scope_abort(
        self: InferenceRowScheduler,
        root_scope: ComputeScope,
        execution_generation: int,
    ) -> None:
        """:meth:`_abort_orchestrator_scope` with the abort's listeners queued, not drained."""
        from api.compute.runtime import get_compute_orchestrator

        get_compute_orchestrator().queue_scope_abort(
            root_scope,
            _row_run_cancelled_error(),
            expected_execution_generation=execution_generation,
        )

    def _remove_run_locked(
        self: InferenceRowScheduler,
        run_id: str,
        *,
        op: RowLifecycleOp = RowLifecycleOp.RETIRE,
    ) -> int | None:
        """Drop scheduler stream maps; apply scores row lifecycle for ``op``.

        Returns the node execution that had claimed the run a ``CANCEL`` dropped,
        else None.

        Lifecycle (shell + drain/token) is owned by
        :func:`api.analytics.scores.row_lifecycle.apply_scores_row_lifecycle`.
        This method owns only the scheduler plane: the run maps, which every op
        pops, so a run that leaves the scheduler is never submitted afterwards
        (a stream accept submits only while its run is in ``_runs``).

        ``CANCEL`` applies lifecycle *before* map drop, so a late persist is
        refused. ``DETACH`` / ``RETIRE`` apply after map drop. Full invalidate
        also clears via :func:`clear_row_runs`. Stream-resolution state is
        kept, so a late peer binding cannot supersede an already-resolved row
        after its live scheduler entry has gone away.
        """
        from api.analytics.scores.row_lifecycle import apply_scores_row_lifecycle

        cancelled: CancelledRowRun | None = None
        if op is RowLifecycleOp.CANCEL:
            # Shell + seal + token before dropping scheduler maps.
            cancelled = apply_scores_row_lifecycle(op, run_id)

        self._runs.pop(run_id, None)
        self._execution_generation_by_run_id.pop(run_id, None)
        if op is not RowLifecycleOp.CANCEL:
            apply_scores_row_lifecycle(op, run_id)
        return None if cancelled is None else cancelled.claimed_generation

    def _adapter_row_run(self: InferenceRowScheduler, run_id: str) -> RowRun | None:
        """Resolve RowRun from the single registry owner (any retained phase)."""
        from api.analytics.scores.tier_row_run_registry import get_row_run

        return get_row_run(run_id)
