"""Process-wide orchestrator adapter for scores inference table stream tier work."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
from api.analytics.military_score_inference.inference_row_runner import (
    InferenceTierJobCallbacks,
    solve_context,
)
from api.analytics.military_score_inference.inference_stream_domain_events import (
    GlobalPauseChanged,
    HeldSolutionsUpdated,
    RowComplete,
    TierProgress,
    WorkAccepted,
)
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
)
from api.analytics.military_score_inference.inference_stream_resolution import (
    InferenceStreamResolutionMixin,
)
from api.analytics.military_score_inference.inference_stream_scope import (
    InferenceStreamScope,
    scores_root_scope_for_session,
)
from api.analytics.military_score_inference.inference_stream_scope_outcomes import (
    InferenceStreamScopeOutcomesMixin,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_stream_teardown import (
    InferenceStreamOrchestratorBinding,
    InferenceStreamTeardownMixin,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    wake_inference_table_stream_multiplex,
)
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeNodeRun, ComputeOrchestrator, ComputeRequest
from api.compute.scope import ComputeScope
from api.errors import ValidationError
from api.off_lock_runner import OffLockRunner
from api.streaming.table_stream.pending_accepts import PendingAccepts
from api.streaming.table_stream.scheduler_orchestrator_attachment import (
    SchedulerOrchestratorAttachment,
)
from api.streaming.table_stream.scope_guard import TableStreamScopeGuard

__all__ = [
    "InferenceRowScheduler",
    "StepAdmission",
    "TierLadderRegistration",
    "create_inference_row_scheduler",
    "get_inference_row_scheduler",
    "reset_inference_row_scheduler_for_tests",
]

OnHeldSolutionsUpdatedCallback = Callable[[InferenceRowStreamSession], None]

# The thread that ends this scheduler's table streams and releases pause.
SCORES_OFF_LOCK_THREAD_NAME = "scores-off-lock"


class TierLadderRegistration(Enum):
    """How ``enqueue_tier_ladder`` registered a RowRun. The RowRun is registered in every case."""

    # The scope's table stream owns the run: a stream binding exists and an
    # accept is pending. The caller submits it with ``accept_pending_run``,
    # paused or not: global pause holds its ``tier_solve`` at the dispatch gate.
    STREAM_BOUND = "stream_bound"
    # No table stream owns the run: there was no stream token, or the token no
    # longer owns the scope. A deferred scores node for the scope is woken, and
    # the run is never accepted by a stream.
    BACKGROUND = "background"
    # The scheduler was built with ``defer_orchestrator_submit`` (tests and
    # diagnostics): the run is registered with the claim precedence stream
    # ownership decides, and nothing is bound, accepted or woken.
    SUBMIT_DEFERRED = "submit_deferred"


@dataclass(frozen=True, slots=True)
class StepAdmission:
    """The node execution that admits a run from inside its own step.

    A scores ``materialize`` or ``tier_solve`` wire build admits at the row's
    own root scope, so this execution is the node that will run the admitted
    ladder. Both fields come from the builder's ``BuildStepJobWireKwargs``:
    ``is_execution_live`` reads the node without the orchestrator lock, so the
    scheduler may ask it under its own lock.
    """

    execution_generation: int
    is_execution_live: Callable[[], bool]


@dataclass(frozen=True, slots=True)
class RunOwnership:
    """A scheduled run's orchestrator root scope and the stream that owns it.

    ``owning_token`` is the stream token that owned the scope when the run
    registered, or None for a background run. A stream end detaches exactly the
    runs its token owns.
    """

    root_scope: ComputeScope
    owning_token: str | None


@dataclass(frozen=True)
class GlobalPauseStatusInputs:
    """The scheduler-owned pause fields, read under the scheduler lock."""

    scope_matches: bool
    globally_paused: bool
    active_session_count: int
    active_scope: InferenceStreamScope | None
    root_scopes: tuple[ComputeScope, ...]


class InferenceRowScheduler(
    InferenceStreamTeardownMixin,
    InferenceStreamScopeOutcomesMixin,
    InferenceStreamResolutionMixin,
):
    """Fair orchestrator adapter: one tier_solve submission per scoreboard row."""

    def __init__(
        self,
        *,
        on_held_solutions_updated: OnHeldSolutionsUpdatedCallback | None = None,
        defer_orchestrator_submit: bool = False,
        worker_count: int | None = None,
    ) -> None:
        self._on_held_solutions_updated = on_held_solutions_updated
        if worker_count == 0:
            defer_orchestrator_submit = True
        # Test-only: nothing is submitted, bound or woken. An in-step admit
        # still records its execution's generation, so cancelling its run
        # aborts the admitting node as it would in production.
        self._defer_orchestrator_submit = defer_orchestrator_submit
        # Root scope and owning stream per run -- RowRun objects live in
        # ``tier_row_run_registry``. Read through ``_run_ids_at_root_scope_locked``,
        # ``_run_ids_owned_by_locked`` and ``_root_scopes_locked``.
        self._runs: dict[str, RunOwnership] = {}
        # Execution identity for cancel abort, captured after submit/wake *outside*
        # the scheduler lock. ``cancel_run`` must never call into the orchestrator
        # while holding ``_lock`` (scheduler → orch nests ABBA with orch drain →
        # scheduler listeners, which also hangs diagnostics snapshot on orch).
        self._execution_generation_by_run_id: dict[str, int] = {}
        # RLock: a scope-outcome listener running on the dispatch caller can re-enter
        # this scheduler. Do not hold the lock across orchestrator-condition acquires
        # (abort_scope, execution generation).
        self._lock = threading.RLock()
        self._scope_guard = TableStreamScopeGuard[InferenceStreamScope]()
        self._stream_bindings: dict[str, InferenceStreamOrchestratorBinding] = {}
        # Read without the lock by the pause dispatch gate. Every clear goes
        # through ``_clear_global_pause_locked``.
        self._globally_paused = False
        # Runs each table stream's end, posted by its connect ``finally``.
        self.off_lock_runner = OffLockRunner(
            thread_name=SCORES_OFF_LOCK_THREAD_NAME, label="Table stream end"
        )
        self._pending_accepts = PendingAccepts()
        # Listener and pause gate are scheduler-lifetime. Do not register here:
        # ``get_inference_row_scheduler`` holds ``_scheduler_lock`` across
        # construction, and ``ensure_registered`` takes the orchestrator
        # condition. Call sites register outside ``_lock``. The gate reads
        # ``_globally_paused``.
        self._orchestrator_attachment = SchedulerOrchestratorAttachment(
            on_scope_outcome=self._on_orchestrator_scope_outcome,
            dispatch_gate=self._pause_dispatch_gate,
        )

    def owns_table_stream(self, stream_token: str) -> bool:
        with self._lock:
            return self._scope_guard.owns_table_stream_locked(stream_token)

    def active_scope_matches(self, scope: InferenceStreamScope) -> bool:
        with self._lock:
            return self._scope_guard.active_scope_matches_locked(scope)

    def should_reschedule_scores_row_after_fleet_persist(
        self,
        scope: InferenceStreamScope,
        event: FleetLedgerPersistedEvent,
        *,
        invalidate_row: Callable[[], None],
    ) -> bool:
        """Return whether scores@N should wipe+reschedule after one fleet ledger persist.

        Own-DAG elision (#204): when scores is already a non-terminal dependent of
        this fleet scope on the same orchestrator DAG (``waiting_deps``, ``ready``,
        ``running``, or ``parked``), skip **both** durable wipe and in-place
        reschedule -- first-pass dataflow is DependencyOutputs. Elision peeks the
        stream binding's orchestrator when a scores stream is open, otherwise the
        process compute orchestrator (cold export-ensure DAG with no stream).
        Ambient / external consumers still wipe then reschedule (reschedule is a
        no-op without a stream controller).

        Orchestrator peeks run outside the scheduler lock so adapters never read
        the live ``nodes`` map under that lock.
        """
        from api.compute.runtime import get_compute_orchestrator

        with self._lock:
            binding = self._stream_binding_for_scope_locked(scope)
            scores_scope = scope.root_scope(event.player_id)
            fleet_scope = self._fleet_scope_for_event(scope, event)
            orchestrator = binding.orchestrator if binding is not None else None

        if orchestrator is None:
            orchestrator = get_compute_orchestrator()

        if self._should_skip_reschedule_for_fleet_persist(
            orchestrator,
            scores_scope,
            fleet_scope,
            event,
        ):
            return False

        with self._lock:
            invalidate_row()
        return True

    def _should_skip_reschedule_for_fleet_persist(
        self,
        orchestrator: ComputeOrchestrator,
        scores_scope: ComputeScope,
        fleet_scope: ComputeScope,
        event: FleetLedgerPersistedEvent,
    ) -> bool:
        """Return whether to skip wipe+reschedule for this fleet persist notification.

        Own-DAG fleet persist notifications fire only after the fleet node is
        ``complete`` (deferred until after ``_complete_node``). Skip when scores is
        a non-terminal dependent of that fleet scope and the completed fleet
        node's materialization version matches the notification. A persist while
        fleet is still non-terminal, or scores that does not depend on this fleet
        node, is treated as external and must wipe+reschedule.
        """
        scores_view = orchestrator.peek_scope_view(scores_scope)
        if scores_view is None or scores_view.is_terminal:
            return False
        if fleet_scope not in scores_view.dependency_scopes:
            return False

        fleet_view = orchestrator.peek_scope_view(fleet_scope)
        if fleet_view is None or fleet_view.state != "complete":
            return False

        return not self._fleet_versions_conflict(fleet_view.result_wire, event)

    def _stream_binding_for_scope_locked(
        self,
        scope: InferenceStreamScope,
    ) -> InferenceStreamOrchestratorBinding | None:
        if not self._scope_guard.active_scope_matches_locked(scope):
            return None
        stream_token = self._scope_guard.active_table_stream_token
        if stream_token is None:
            return None
        return self._stream_bindings.get(stream_token)

    @staticmethod
    def _fleet_scope_for_event(
        scope: InferenceStreamScope,
        event: FleetLedgerPersistedEvent,
    ) -> ComputeScope:
        from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID

        return ComputeScope(
            analytic_id=FLEET_ANALYTIC_ID,
            game_id=scope.game_id,
            perspective=scope.perspective,
            turn=event.fleet_turn,
            player_id=event.player_id,
        )

    @staticmethod
    def _fleet_versions_conflict(
        fleet_result_wire: object | None,
        event: FleetLedgerPersistedEvent,
    ) -> bool:
        from api.analytics.fleet.serialization import (
            materialization_version_from_fleet_compute_result_wire,
        )

        stream_version = materialization_version_from_fleet_compute_result_wire(fleet_result_wire)
        if stream_version is None:
            return False
        return stream_version != event.materialization_version

    def row_run_for_player(
        self,
        scope: InferenceStreamScope,
        player_id: int,
    ) -> RowRun | None:
        """Return the live ``REGISTERED`` RowRun for this player, if any.

        Returns the run that holds the scope now
        (``tier_row_run_registry.get_row_run_for_scope``), so a duplicate run
        for the same scope that loses the ranking never shadows it. ``DETACHED``
        shells (and cancelled admissions with no shell) are not re-attached here.
        """
        from api.analytics.scores.tier_row_run_registry import get_row_run_for_scope

        return get_row_run_for_scope(scope.root_scope(player_id))

    def global_pause_status(self, scope: InferenceStreamScope) -> dict[str, object]:
        with self._lock:
            inputs = self._global_pause_status_inputs_locked(scope)
        return self._global_pause_status_from_inputs(scope, inputs)

    def _global_pause_status_inputs_locked(
        self,
        scope: InferenceStreamScope,
    ) -> GlobalPauseStatusInputs:
        """Scheduler-owned pause fields. Caller holds ``self._lock``."""
        active_scope = self._scope_guard.active_scope
        scope_matches = active_scope == scope
        return GlobalPauseStatusInputs(
            scope_matches=scope_matches,
            globally_paused=self._globally_paused,
            active_session_count=len(self._runs) if scope_matches else 0,
            active_scope=active_scope,
            root_scopes=self._root_scopes_locked(),
        )

    def _global_pause_status_from_inputs(
        self,
        scope: InferenceStreamScope,
        inputs: GlobalPauseStatusInputs,
    ) -> dict[str, object]:
        """Build the pause status wire; may peek the orchestrator (no scheduler lock).

        Pause holds work only at the dispatch gate, so the held counts are the
        gate-held ``ready`` nodes on the orchestrator the gate is registered on:
        step index 0 is a held job, a later step a held continuation.
        """
        held_jobs = 0
        held_continuations = 0
        orchestrator = self._orchestrator_attachment.registered_orchestrator()
        if inputs.globally_paused and inputs.scope_matches and orchestrator is not None:
            ready_steps = orchestrator.peek_ready_step_indexes(inputs.root_scopes)
            for step_index in ready_steps.values():
                if step_index == 0:
                    held_jobs += 1
                else:
                    held_continuations += 1
        active_scope = inputs.active_scope
        return {
            "gameId": scope.game_id,
            "perspective": scope.perspective,
            "turn": scope.turn_number,
            "paused": inputs.globally_paused and inputs.scope_matches,
            "activeScope": (
                {
                    "gameId": active_scope.game_id,
                    "perspective": active_scope.perspective,
                    "turn": active_scope.turn_number,
                }
                if active_scope is not None
                else None
            ),
            "heldJobCount": held_jobs,
            "heldContinuationCount": held_continuations,
            "activeSessionCount": inputs.active_session_count,
        }

    def _require_active_stream_for_scope_locked(self, scope: InferenceStreamScope) -> None:
        if not self._scope_guard.has_active_table_stream or self._scope_guard.active_scope != scope:
            raise ValidationError(
                "Global pause requires an active inference table stream for this scope."
            )

    def pause_globally(self, scope: InferenceStreamScope) -> dict[str, object]:
        """Soft pause: hold tier_solve dispatch; in-flight tier work is not cancelled.

        The pause gate is installed on the live process orchestrator before this
        takes the scheduler lock, so a replaced orchestrator still honors pause.
        It runs before the scope check; a rejected pause leaves it in place,
        which is harmless because the gate holds nothing until pause is set. A
        stream's end releases pause on the scheduler's off-lock runner.
        """
        self._orchestrator_attachment.ensure_registered()
        with self._lock:
            self._require_active_stream_for_scope_locked(scope)
            already_paused = self._globally_paused
            self._globally_paused = True
            if not already_paused:
                self._broadcast_global_pause_locked(paused=True)
            inputs = self._global_pause_status_inputs_locked(scope)
        return self._global_pause_status_from_inputs(scope, inputs)

    def resume_globally(self, scope: InferenceStreamScope) -> dict[str, object]:
        """Clear global pause and release the work it held."""
        with self._lock:
            self._require_active_stream_for_scope_locked(scope)
            was_paused = self._clear_global_pause_locked()
            inputs = self._global_pause_status_inputs_locked(scope)
        if was_paused:
            self._dispatch_after_pause_cleared()
        return self._global_pause_status_from_inputs(scope, inputs)

    def _clear_global_pause_locked(self) -> bool:
        """Clear global pause; return whether it was set. Caller holds ``self._lock``.

        Clearing pause releases held work. Pause holds work only at the
        dispatch gate, so a caller that gets True runs
        ``_dispatch_after_pause_cleared`` once its lock is released.
        """
        if not self._globally_paused:
            return False
        self._globally_paused = False
        self._broadcast_global_pause_locked(paused=False)
        return True

    def _dispatch_after_pause_cleared(self) -> None:
        """Release the nodes the pause gate held, in one dispatch pass.

        The single release path for every caller that cleared pause. It
        releases on the orchestrator the gate is registered on and never
        registers anything, so it does nothing once the attachment is shut
        down. The pass commits, and submits pool steps, on this thread; any
        inline step it releases runs on the orchestrator's background lane
        (``release_ready_work``). Caller must not hold ``self._lock``: the pass
        takes the orchestrator condition.
        """
        orchestrator = self._orchestrator_attachment.registered_orchestrator()
        if orchestrator is not None:
            orchestrator.release_ready_work()

    def unregister_session(self, run_id: str) -> None:
        with self._lock:
            self._remove_run_locked(run_id)

    def forget_runs(self, run_ids: tuple[str, ...]) -> None:
        """Drop runs the tier registry already retired from the scheduler's run maps.

        Pops ``_runs``, the cached execution generations and pending accepts
        only.
        """
        with self._lock:
            self._forget_runs_locked(run_ids)

    def _run_ids_at_root_scope_locked(self, root_scope: ComputeScope) -> list[str]:
        """Run ids scheduled at ``root_scope``. Caller holds ``self._lock``."""
        return [run_id for run_id, entry in self._runs.items() if entry.root_scope == root_scope]

    def _run_ids_owned_by_locked(self, stream_token: str) -> list[str]:
        """Run ids whose owning stream is ``stream_token``. Caller holds ``self._lock``."""
        return [
            run_id for run_id, entry in self._runs.items() if entry.owning_token == stream_token
        ]

    def _root_scopes_locked(self) -> tuple[ComputeScope, ...]:
        """Every scheduled run's root scope. Caller holds ``self._lock``."""
        return tuple(entry.root_scope for entry in self._runs.values())

    def _forget_runs_locked(self, run_ids: tuple[str, ...]) -> None:
        """The map side of :meth:`forget_runs`. Caller holds ``self._lock``."""
        for run_id in run_ids:
            self._runs.pop(run_id, None)
            self._execution_generation_by_run_id.pop(run_id, None)
        self._pending_accepts.discard_all(run_ids)

    def enqueue_tier_ladder(
        self,
        session: InferenceRowStreamSession,
        *,
        orchestration: InferenceStreamOrchestration | None = None,
        stream_token: str | None = None,
    ) -> TierLadderRegistration:
        """Register one tier ladder RowRun and decide, once, which stream owns it.

        The RowRun is always registered. Under ``self._lock`` the owning stream
        is ``stream_token`` while that token still owns the scope, decided
        before the run is registered. With an owner the run is
        ``STREAM_BOUND`` and the caller runs ``accept_pending_run``, whether
        or not the stream is globally paused: pause holds the run's
        ``tier_solve`` at the dispatch gate, not here. With no owner the run
        is ``BACKGROUND``, and after the lock the scheduler remembers the
        scope's node execution so
        ``cancel_run`` can abort it: that covers no token at all, whatever
        stream is active, and a token that lost the scope to another stream.
        A submit-deferred scheduler returns ``SUBMIT_DEFERRED`` after
        registering, and neither binds the run nor touches the process
        orchestrator. (An in-step admit on such a scheduler does record its
        execution's generation, so a cancel of that run aborts its node: see
        ``enqueue_step_tier_ladder``.)

        Registration is the last fallible step of the stream-bound path: the
        orchestrator callbacks are registered before ``self._lock`` is taken
        (that takes the orchestrator condition, so never under this lock), and
        the stream binding is built in the same hold before the run registers.
        A failure before registration leaves nothing registered.

        Ownership also decides the run's claim precedence: an owned run
        registers ``STREAM`` and any other ``BACKGROUND``, which the
        registry's ranking (``tier_row_run_registry._rank_scope_runs_locked``)
        orders. A run that loses the ranking stays registered beside the
        winner until the scope's next ladder claim retires it, and wins that
        claim if the runs above it have left. Duplicates come from an export
        admit that checked for a run before its fleet I/O, a connect admission
        that lost its scope on a T -> T' -> T toggle, and an admit at a scope a
        stream has claimed in ``begin_scope`` but not yet attached its
        controller to: an export admit passes the token of the stream attached
        at its own scope, so that admit has none and registers ``BACKGROUND``,
        and the stream's own ``STREAM`` admission then outranks it.
        """
        if not self._defer_orchestrator_submit:
            self._orchestrator_attachment.ensure_registered()
        with self._lock:
            owning_token = self._owning_token_locked(stream_token)
            binding = (
                self._binding_for_stream_locked(owning_token, session=session)
                if owning_token is not None and not self._defer_orchestrator_submit
                else None
            )
            root_scope = self._register_run_locked(
                session, orchestration=orchestration, owning_token=owning_token
            )
            if self._defer_orchestrator_submit:
                return TierLadderRegistration.SUBMIT_DEFERRED
            if binding is not None:
                # Accept is separate so connect can paint every player before submit.
                # Submit stays outside this lock: it drains listeners that re-enter
                # the scheduler.
                self._pending_accepts.register(
                    session.run_id,
                    self._tier_accept(binding, root_scope, session.run_id),
                )
                return TierLadderRegistration.STREAM_BOUND
        # No stream submits this run. Remember the scope's node execution so a
        # cancel of this run aborts that node.
        self._remember_execution_generation_for_scope(root_scope)
        return TierLadderRegistration.BACKGROUND

    def enqueue_step_tier_ladder(
        self,
        session: InferenceRowStreamSession,
        *,
        orchestration: InferenceStreamOrchestration,
        stream_token: str | None,
        step: StepAdmission,
    ) -> bool:
        """Register a RowRun admitted from inside ``step``'s own execution; submit nothing.

        The admitting execution is the node at the run's root scope, so it
        runs the ladder itself (its next ``claim_tier_ladder`` takes the run)
        and a submit would only attach to it. Returns whether the run
        registered: an execution that has ended registers nothing and returns
        False, so it never stands in for an aborted or cancelled node.

        One ``self._lock`` hold checks liveness, decides ownership as
        ``enqueue_tier_ladder`` does, registers the run and records
        ``step``'s generation for it, so a ``cancel_row_run`` right after
        the admit aborts the admitting execution. Only the new run's
        generation is recorded; other runs at the scope keep theirs.

        The orchestrator callbacks are registered first, outside the lock: an
        in-step admit on a cold export or MCP ensure may be the first to need
        the scope-outcome listener and pause gate. Once the lock is released,
        and only when a stream owns the row, the stream's soft-terminal row is
        reopened and ``WorkAccepted`` is emitted. A submit-deferred scheduler
        skips the callbacks, the reopen and the emit, and still records the
        generation.
        """
        if not self._defer_orchestrator_submit:
            self._orchestrator_attachment.ensure_registered()
        with self._lock:
            if not step.is_execution_live():
                return False
            owning_token = self._owning_token_locked(stream_token)
            root_scope = self._register_run_locked(
                session, orchestration=orchestration, owning_token=owning_token
            )
            self._execution_generation_by_run_id[session.run_id] = step.execution_generation
        if owning_token is not None and not self._defer_orchestrator_submit:
            self._reopen_stream_row_for_force_fresh(root_scope)
            self._emit_work_accepted(root_scope)
        return True

    def _owning_token_locked(self, stream_token: str | None) -> str | None:
        """``stream_token`` while it still owns the scope, else None. Caller holds the lock."""
        if stream_token is not None and self._scope_guard.owns_table_stream_locked(stream_token):
            return stream_token
        return None

    def _register_run_locked(
        self,
        session: InferenceRowStreamSession,
        *,
        orchestration: InferenceStreamOrchestration | None,
        owning_token: str | None,
    ) -> ComputeScope:
        """Register ``session``'s RowRun and its callbacks, then insert it in ``_runs``.

        Caller holds ``self._lock``. The owner sets the claim precedence.
        Registration is the last fallible step, so a raise leaves no ``_runs``
        entry. Returns the run's root scope.
        """
        from api.analytics.scores.tier_row_run_registry import (
            ClaimPrecedence,
            new_tier_row_run,
            register_row_run,
        )

        row_run = new_tier_row_run(session, orchestration=orchestration)
        register_row_run(
            row_run,
            precedence=(
                ClaimPrecedence.STREAM if owning_token is not None else ClaimPrecedence.BACKGROUND
            ),
        )
        self._register_tier_callbacks_for_run(row_run)
        root_scope = scores_root_scope_for_session(session)
        self._runs[session.run_id] = RunOwnership(root_scope, owning_token)
        return root_scope

    def accept_pending_run(self, run_id: str) -> None:
        """Submit a run whose accept is still pending. A second call is a no-op."""
        self._pending_accepts.accept(run_id)

    def _tier_accept(
        self,
        binding: InferenceStreamOrchestratorBinding,
        root_scope: ComputeScope,
        run_id: str,
    ) -> Callable[[], None]:
        def accept() -> None:
            with self._lock:
                row_run = self._adapter_row_run(run_id)
                if row_run is None or row_run.session.cancel_token.is_cancelled():
                    return
            self._orchestrator_attachment.ensure_registered()
            self._submit_tier_solve(binding, root_scope)

        return accept

    def cancel_row_run(self, run_id: str) -> None:
        """Cancel one row run and drop its pending accept."""
        with self._lock:
            self._pending_accepts.discard(run_id)
        self.cancel_run(run_id)

    def clear_global_pause_for_replaced_rows(self, scope: InferenceStreamScope) -> None:
        """Clear global pause at the active ``scope`` once its rows were replaced.

        Recompute reschedules every row at ``scope`` while still paused, so the
        cancelled rows' nodes are aborted while the gate holds them and the
        replacement rows' nodes wait at the gate. Clearing pause then releases
        them in one dispatch pass.
        """
        with self._lock:
            if self._scope_guard.active_scope != scope:
                return
            was_paused = self._clear_global_pause_locked()
        if was_paused:
            self._dispatch_after_pause_cleared()

    def shutdown(self) -> None:
        """Reset adapter state; safe for test teardown after dropping a service stack.

        Closes the off-lock runner first: the queued stream ends, and any work
        they post, run, and every later post is refused. Then drains the bound
        orchestrator's background lane, so lane work posted until then,
        including the inline steps a stream end's pause release handed there,
        runs against the live callbacks. Only then are the orchestrator
        callbacks unregistered. A runner or lane that outlives its wait is
        logged, and its remaining work runs after the callbacks are gone.
        Safe to call more than once; streams cannot end on the scheduler
        afterwards.
        """
        self.off_lock_runner.close()
        self._orchestrator_attachment.drain_background_lane()
        self._orchestrator_attachment.shutdown()
        with self._lock:
            self._invalidate_retained_state_locked()

    def deliver_held_solutions_to_stream(self, session: InferenceRowStreamSession) -> bool:
        """Queue the run's held top-K on its stream and wake the multiplex.

        Stream-only: no inference evidence is announced, so no fleet or scores
        epoch moves. Returns False, delivering nothing, when the run holds no
        solutions or its accelerated segment does not stream solutions. The
        observation and segment come from the run's ladder orchestration.
        """
        row_run = self._adapter_row_run(session.run_id)
        if row_run is None:
            return False
        state = row_run.ladder.ladder_state
        if state.catalog is None or not state.merged_solutions:
            return False
        orchestration = row_run.ladder.orchestration
        segment_id: str | None = None
        if orchestration is not None:
            if not orchestration.should_emit_streaming_solutions():
                return False
            segment_id = orchestration.current_segment().segment_id
        observation, _turn = solve_context(row_run)
        session.event_queue.put(
            HeldSolutionsUpdated(
                solutions=tuple(state.merged_solutions),
                catalog=state.catalog,
                observation=observation,
                segment_id=segment_id,
            )
        )
        self._wake_multiplex_for_session(session)
        return True

    def _emit_held_solutions(self, session: InferenceRowStreamSession) -> None:
        """Deliver an admitted solution's held top-K, then announce the inference evidence."""
        if self.deliver_held_solutions_to_stream(session) and (
            self._on_held_solutions_updated is not None
        ):
            self._on_held_solutions_updated(session)

    def _emit_progress(self, session: InferenceRowStreamSession) -> None:
        row_run = self._adapter_row_run(session.run_id)
        if row_run is None:
            return
        state = row_run.ladder.ladder_state
        if state.catalog is None:
            return
        session.event_queue.put(
            TierProgress(
                policy_step_id=state.catalog.policy_step_id,
                combo_count=len(state.catalog.ship_build_combos),
                held_count=len(state.merged_solutions),
            )
        )
        self._wake_multiplex_for_session(session)

    def _emit_tier_started_progress(self, session: InferenceRowStreamSession) -> None:
        row_run = self._adapter_row_run(session.run_id)
        if row_run is None:
            return
        state = row_run.ladder.ladder_state
        if state.next_step_index >= len(state.policy_steps):
            return
        step = state.policy_steps[state.next_step_index]
        session.event_queue.put(
            TierProgress(
                policy_step_id=step.id,
                held_count=len(state.merged_solutions),
            )
        )
        self._wake_multiplex_for_session(session)

    def _register_tier_callbacks_for_run(self, row_run: RowRun) -> None:
        from api.analytics.scores.tier_row_run_registry import register_tier_callbacks

        session = row_run.session

        def callbacks() -> InferenceTierJobCallbacks:
            return InferenceTierJobCallbacks(
                emit_tier_started_progress=lambda: self._emit_tier_started_progress(session),
                emit_progress=lambda: self._emit_progress(session),
                emit_held_solutions=lambda: self._emit_held_solutions(session),
            )

        register_tier_callbacks(row_run.run_id, callbacks())

    def _binding_for_stream_locked(
        self,
        stream_token: str,
        *,
        session: InferenceRowStreamSession,
    ) -> InferenceStreamOrchestratorBinding:
        """Install a stream binding. Caller holds ``self._lock``.

        The binding stores query context only. The pause gate is registered once
        for the scheduler, not per stream.
        """
        from api.compute.runtime import get_compute_orchestrator

        existing = self._stream_bindings.get(stream_token)
        if existing is not None:
            return existing
        query_ctx = _query_context_for_session(session, scheduler=self)
        binding = InferenceStreamOrchestratorBinding(
            orchestrator=get_compute_orchestrator(),
            query_context=query_ctx,
        )
        self._stream_bindings[stream_token] = binding
        return binding

    def _broadcast_global_pause_locked(self, *, paused: bool) -> None:
        event = GlobalPauseChanged(paused=paused)
        for run_id in self._runs:
            row_run = self._adapter_row_run(run_id)
            if row_run is not None:
                row_run.session.event_queue.put(event)

    def _submit_tier_solve(
        self,
        binding: InferenceStreamOrchestratorBinding,
        root_scope: ComputeScope,
    ) -> None:
        """Submit/wake tier_solve for ``root_scope``. Caller must not hold ``_lock``."""
        if self._defer_orchestrator_submit:
            return
        from api.analytics.scores.compute_orchestration import SCORES_TIER_SOLVE

        # force_fresh may replace a prior empty/admission terminal. Reopen the multiplex
        # row so progress drains and a later RowComplete can upgrade the soft terminal.
        self._reopen_stream_row_for_force_fresh(root_scope)
        binding.orchestrator.submit(
            ComputeRequest(
                scope=root_scope,
                step_kind=SCORES_TIER_SOLVE,
                force_fresh=True,
                ctx=binding.query_context,
            )
        )
        self._remember_execution_generation_for_scope(
            root_scope,
            orchestrator=binding.orchestrator,
        )
        self._emit_work_accepted(root_scope)

    def _remember_execution_generation_for_scope(
        self,
        root_scope: ComputeScope,
        *,
        orchestrator: ComputeOrchestrator | None = None,
    ) -> None:
        """Cache orchestrator execution identity for later generation-scoped cancel.

        Must run without the scheduler lock held: samples the orchestrator condition.
        """
        from api.compute.runtime import get_compute_orchestrator

        orch = orchestrator if orchestrator is not None else get_compute_orchestrator()
        generation = orch.execution_generation_for_scope(root_scope)
        if generation is None:
            return
        with self._lock:
            for run_id in self._run_ids_at_root_scope_locked(root_scope):
                self._execution_generation_by_run_id[run_id] = generation

    def _pause_dispatch_gate(self, node: ComputeNodeRun) -> bool:
        from api.analytics.scores.compute_orchestration import SCORES_TIER_SOLVE_PROFILE_INDEX

        if not self._globally_paused:
            return True
        if node.scope.analytic_id != SCORES_ANALYTIC_ID:
            return True
        return node.profile_step_index != SCORES_TIER_SOLVE_PROFILE_INDEX

    @staticmethod
    def _row_complete_from_result_wire(result_wire: object | None) -> RowComplete | None:
        if not isinstance(result_wire, dict):
            return None
        row_complete = result_wire.get("rowComplete")
        if isinstance(row_complete, RowComplete):
            return row_complete
        return None

    def _emit_work_accepted(self, root_scope: ComputeScope) -> None:
        with self._lock:
            sessions = []
            for run_id in self._run_ids_at_root_scope_locked(root_scope):
                row_run = self._adapter_row_run(run_id)
                if row_run is None or row_run.session.cancel_token.is_cancelled():
                    continue
                sessions.append(row_run.session)
        for session in sessions:
            session.event_queue.put(WorkAccepted())
            self._wake_multiplex_for_session(session)

    @staticmethod
    def _wake_multiplex_for_session(session: InferenceRowStreamSession) -> None:
        wake_inference_table_stream_multiplex(InferenceStreamScope.from_session(session))


def _query_context_for_session(
    session: InferenceRowStreamSession,
    *,
    scheduler: InferenceRowScheduler,
) -> AnalyticQueryContext:
    """Bind the stream scheduler onto scores export services without dropping ``ensure_turn``.

    Production streams pass the factory-built leader ctx on the session. This
    replaces only the scheduler-bound scores bundle. Admit raises if that ctx
    or its scores bundle is missing -- tests that never submit a DAG must attach
    a ctx at the test site rather than reconstructing from the session bag here.
    The bundle carries the backend's hull mask overrides, which only the ctx's
    builder can supply.
    """
    from api.analytics.scores.export_services import ScoresExportContext

    ctx = session.query_context
    if ctx is None:
        raise ValueError(
            "scores table-stream admit requires AnalyticQueryContext; "
            "production must pass the TurnAnalyticService factory ctx"
        )

    export_services = dict(ctx.export_services)
    injected_scores_services = export_services.get(SCORES_ANALYTIC_ID)
    if not isinstance(injected_scores_services, ScoresExportContext):
        raise ValueError(
            "scores table-stream admit requires a ScoresExportContext in the session's "
            f"query context; got {type(injected_scores_services).__name__}"
        )
    export_services[SCORES_ANALYTIC_ID] = replace(injected_scores_services, scheduler=scheduler)
    return replace(ctx, export_services=export_services)


def create_inference_row_scheduler(
    *,
    on_held_solutions_updated: OnHeldSolutionsUpdatedCallback | None = None,
) -> InferenceRowScheduler:
    return InferenceRowScheduler(on_held_solutions_updated=on_held_solutions_updated)


_scheduler: InferenceRowScheduler | None = None
_scheduler_lock = threading.Lock()


def inference_row_scheduler_if_initialized() -> InferenceRowScheduler | None:
    """Return the process scheduler when already constructed (no lazy init)."""
    return _scheduler


def get_inference_row_scheduler(
    *,
    on_held_solutions_updated: OnHeldSolutionsUpdatedCallback | None = None,
) -> InferenceRowScheduler:
    global _scheduler
    with _scheduler_lock:
        if _scheduler is None:
            _scheduler = create_inference_row_scheduler(
                on_held_solutions_updated=on_held_solutions_updated,
            )
        return _scheduler


def reset_inference_row_scheduler_for_tests() -> None:
    """Drop the process-wide scheduler (tests only)."""
    global _scheduler
    from api.analytics.scores.tier_row_run_registry import reset_tier_row_run_registry_for_tests
    from api.compute.runtime import reset_orchestrators_for_tests
    from api.streaming.table_stream.row_stream_resolution_registry import (
        reset_stream_resolution_registry_for_tests,
    )

    with _scheduler_lock:
        if _scheduler is not None:
            _scheduler.shutdown()
        _scheduler = None
    reset_orchestrators_for_tests()
    reset_tier_row_run_registry_for_tests()
    reset_stream_resolution_registry_for_tests()
    from api.compute.pools import shutdown_compute_worker_pool_for_tests

    shutdown_compute_worker_pool_for_tests()
