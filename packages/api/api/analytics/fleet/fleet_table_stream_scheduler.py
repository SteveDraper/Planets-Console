"""Process-wide scheduler adapter for fleet table stream orchestrator submissions."""

from __future__ import annotations

import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass

from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.compute_scope import fleet_compute_scope
from api.analytics.fleet.constants import ANALYTIC_ID
from api.analytics.fleet.fleet_table_player_run import (
    FleetLedgerWireProgressTracker,
    FleetPlayerStreamSession,
    _initial_wire_before_ledger,
    wire_materialized_complete_event,
    wire_materialized_player_events,
)
from api.analytics.fleet.fleet_table_stream_registry import wake_fleet_table_stream_multiplex
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.injected_services import FleetComputeServices, resolve_fleet_services
from api.analytics.fleet.persistence import (
    FleetLedgerWriteNotice,
    FleetSnapshotPersistenceService,
    register_fleet_ledger_write_listener,
)
from api.analytics.fleet.serialization import persisted_ledger_paint_from_result_wire
from api.analytics.fleet.types import PersistedFleetLedger, PersistedLedgerPaint
from api.compute.orchestrator import ComputeOrchestrator, ComputeRequest
from api.compute.orchestrator_observers import ScopeLifecycleSnapshot
from api.compute.persistence import defers_to_persistence
from api.compute.runtime import get_compute_orchestrator
from api.compute.scope import ComputeScope
from api.models.game import TurnInfo
from api.off_lock_runner import OffLockRunner
from api.streaming.table_stream.connect import AdmissionSubmit
from api.streaming.table_stream.scheduler_orchestrator_attachment import (
    SchedulerOrchestratorAttachment,
)
from api.streaming.table_stream.scope_guard import TableStreamScopeGuard
from api.transport.fleet_table_stream import (
    fleet_error_event,
    fleet_ledger_write_event,
    fleet_work_accepted_event,
)

__all__ = [
    "FleetPlayerRegistration",
    "FleetTableStreamScheduler",
    "get_fleet_table_stream_scheduler",
    "publish_saved_host_turn_ledger",
    "reset_fleet_table_stream_scheduler_for_tests",
]


@dataclass(frozen=True)
class _FleetStreamOrchestratorBinding:
    """One table-stream's leader context on the process-wide singleton orchestrator.

    Shared by every run admitted under the stream's token; each run holds it for
    its own lifetime. Query context only. The scope-outcome listener is
    scheduler-lifetime; see ``SchedulerOrchestratorAttachment``.
    """

    orchestrator: ComputeOrchestrator
    query_context: AnalyticQueryContext


@dataclass
class _FleetPlayerOrchestratorRun:
    """One admitted player run and the stream binding it was admitted under.

    Its accept and the scope-outcome listener read the binding and root scope
    from the run, never from the scheduler's stream bindings.
    """

    session: FleetPlayerStreamSession
    host_turn_number: int
    progress_tracker: FleetLedgerWireProgressTracker
    root_scope: ComputeScope
    binding: _FleetStreamOrchestratorBinding


@dataclass(frozen=True)
class FleetPlayerRegistration:
    """A registered player run and the accept that submits it on its binding's orchestrator."""

    session: FleetPlayerStreamSession
    admission_submit: AdmissionSubmit


# The thread that ends this scheduler's table streams.
FLEET_OFF_LOCK_THREAD_NAME = "fleet-off-lock"


class FleetTableStreamScheduler:
    """Table-stream adapter: one orchestrator submission per player (fair submit).

    Fairness is about **submit** grain (one DAG root per player), not wire
    serialization. The connect path multiplexes all admitted player queues so
    progress events from any player reach the SPA as compute completes.

    A run is registered (its accept may submit) exactly while it is in
    ``_runs``. Which registered run is a player's live run is the
    controller's to say, through its latest installed attempt. Every exit pops
    ``_runs`` through ``cancel_player_run`` (cancel and a released attempt)
    or ``_drop_active_stream_state_locked`` (preempt, scope change, owner end
    and shutdown).
    """

    def __init__(self) -> None:
        self._runs: dict[str, _FleetPlayerOrchestratorRun] = {}
        self._lock = threading.Lock()
        self._scope_guard = TableStreamScopeGuard[FleetTableStreamScope]()
        self._stream_bindings: dict[str, _FleetStreamOrchestratorBinding] = {}
        self._orchestrator_attachment = SchedulerOrchestratorAttachment(
            on_scope_outcome=self._on_orchestrator_scope_outcome,
        )
        # Runs each table stream's end, posted by its connect ``finally``.
        self.off_lock_runner = OffLockRunner(
            thread_name=FLEET_OFF_LOCK_THREAD_NAME, label="Table stream end"
        )
        self._subscribe_to_ledger_writes()

    def begin_scope(self, scope: FleetTableStreamScope) -> str:
        """Claim the active fleet table-stream scope.

        Preempt drops runs under ``self._lock``. The scope-outcome listener is
        registered after that lock is released, once per process orchestrator.
        """
        with self._lock:
            token = self._scope_guard.begin_scope_locked(
                scope,
                on_same_scope_preempt=self._drop_active_stream_state_locked,
                on_scope_change=self._invalidate_retained_state_locked,
            )
        self._orchestrator_attachment.ensure_registered()
        return token

    def owns_table_stream(self, stream_token: str) -> bool:
        with self._lock:
            return self._scope_guard.owns_table_stream_locked(stream_token)

    def active_scope_matches(self, scope: FleetTableStreamScope) -> bool:
        with self._lock:
            return self._scope_guard.active_scope_matches_locked(scope)

    def enqueue_player_run(
        self,
        session: FleetPlayerStreamSession,
        *,
        fleet_services: FleetComputeServices,
        persistence: FleetSnapshotPersistenceService,
        query_context: AnalyticQueryContext,
        stream_token: str,
    ) -> FleetPlayerRegistration | None:
        """Admit one fleet player run and return its registration with its accept.

        Persistence reads (``get_ledger`` / chain-anchor walk / deep-copy) and
        ``orchestrator.submit`` must run **outside** ``self._lock``. Scores
        ``tier_solve`` admits call ``reschedule_fleet_table_player`` on the pool
        worker; holding this lock across storage deep-copy wedged all workers and
        the fleet multiplex ``owns_table_stream`` poll (game 680224 turn 13 to 14).

        The caller runs the registration's ``admission_submit`` after admission.
        Connect holds it until every player's paint has been yielded. It
        submits only while the run is still in ``_runs``.

        Every admitted enqueue registers a new run for ``session``, even when
        another run for the same player is registered, and returns it.
        None means rejected: ``stream_token`` lost the scope.
        Registration is the last fallible step: the orchestrator callbacks are
        registered and the ledger is read before the run is registered, so a
        failure leaves nothing registered.
        """
        host_turn = session.turn
        host_turn_number = host_turn.settings.turn
        player_id = session.player_id
        game_id = fleet_services.game_id
        perspective = fleet_services.perspective

        with self._lock:
            if not self._scope_guard.owns_table_stream_locked(stream_token):
                return None

        # Ledger load deep-copies the fleet document -- never under ``self._lock``.
        before_persisted = persistence.get_ledger(
            game_id,
            perspective,
            host_turn_number,
            player_id,
        )
        wire_before = _initial_wire_before_ledger(
            persistence=persistence,
            game_id=game_id,
            perspective=perspective,
            player_id=player_id,
            host_turn=host_turn,
            before_persisted=before_persisted,
        )

        self._orchestrator_attachment.ensure_registered()
        with self._lock:
            if not self._scope_guard.owns_table_stream_locked(stream_token):
                return None
            binding = self._binding_for_stream_locked(
                stream_token,
                query_context=query_context,
            )
            progress_tracker = FleetLedgerWireProgressTracker(
                host_turn=host_turn,
                wire_before=wire_before,
            )
            root_scope = fleet_compute_scope(
                game_id=game_id,
                perspective=perspective,
                turn=host_turn_number,
                player_id=player_id,
            )
            self._runs[session.run_id] = _FleetPlayerOrchestratorRun(
                session=session,
                host_turn_number=host_turn_number,
                progress_tracker=progress_tracker,
                root_scope=root_scope,
                binding=binding,
            )
        return FleetPlayerRegistration(
            session=session,
            admission_submit=AdmissionSubmit(
                run_id=session.run_id,
                accept=self._player_accept(session.run_id),
                orchestrator=binding.orchestrator,
            ),
        )

    def _player_accept(self, run_id: str) -> Callable[[], None]:
        """Return the accept for ``run_id``: submit the run while it is in ``_runs``.

        The binding and root scope come from the run, read under ``self._lock``.
        """

        def accept() -> None:
            with self._lock:
                run = self._runs.get(run_id)
            if run is None:
                return
            self._orchestrator_attachment.ensure_registered()
            self._submit_accepted_player_run(run)

        return accept

    def _submit_accepted_player_run(self, run: _FleetPlayerOrchestratorRun) -> None:
        # Submit outside the scheduler lock: ``orchestrator.submit`` drains diagnostics
        # listeners and may re-enter scores persist / fleet reschedule paths that need
        # this lock (ABBA with pool workers finishing ``tier_solve`` persist).
        # force_fresh: scores evidence invalidation reschedules while a prior fleet@N
        # node may still be ``complete`` on this orchestrator (hollow after ledger
        # wipe). Closed-stream wakes use the same primitive via ``wake_fleet_scope``.
        # Without force_fresh, submit attaches to that terminal and never rematerializes.
        run.binding.orchestrator.submit(
            ComputeRequest(
                scope=run.root_scope,
                force_fresh=True,
                ctx=run.binding.query_context,
            )
        )
        run.session.event_queue.put(fleet_work_accepted_event())
        _wake_multiplex_for_session(run.session)

    def cancel_player_run(self, run_id: str) -> None:
        """Token-only cancel -- no scores-style shell admission or abort_scope.

        Fleet does not retain row-run shells. Drain silence is the generic
        multiplex token-observed ``stream_drain.seal_canceled`` path; reschedule
        submits with ``force_fresh=True``. See ADR 0006 (fleet cancel asymmetry).
        """
        with self._lock:
            run = self._runs.get(run_id)
            if run is not None:
                run.session.cancel_token.cancel()
            self._runs.pop(run_id, None)

    def end_table_stream(self, scope: FleetTableStreamScope, stream_token: str, /) -> None:
        """End one stream: when it still owns the scope, drop every run and binding.

        Every fleet run belongs to the active stream (a preempt or scope change
        drops all runs, and admission rejects any other token), so an owner end
        cancels every run token and drops the runs (each with the binding it
        holds), so their accepts submit nothing, and the token-keyed stream
        bindings. A stream that no longer owns the scope ends without touching
        the current stream's state. Never calls into the orchestrator. A table
        stream's connect posts it to the off-lock runner.
        """
        with self._lock:
            if self._scope_guard.end_table_stream_locked(scope, stream_token):
                self._drop_active_stream_state_locked()

    def shutdown(self) -> None:
        """Drop all stream state and unregister the orchestrator and ledger listeners.

        Closes the off-lock runner first: the queued stream ends, and any work
        they post, run, and every later post is refused. Then drains the bound
        orchestrator's background lane, so lane work posted until then runs
        against the live callbacks. Only then is the stream state dropped and
        the listeners unregistered. A runner or lane that outlives its wait is
        logged, and its remaining work runs after the stream state is dropped.
        Safe to call more than once, and for test teardown after dropping a
        service stack; streams cannot end on the scheduler afterwards.
        """
        self.off_lock_runner.close()
        self._orchestrator_attachment.drain_background_lane()
        with self._lock:
            self._drop_active_stream_state_locked()
        self._orchestrator_attachment.shutdown()
        self._unregister_ledger_write()

    def publish_saved_host_turn_ledger(
        self,
        *,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        persisted: PersistedFleetLedger,
        evidence_gaps: frozenset[EvidenceGapKind],
    ) -> None:
        """Emit a host-turn ledger save, with its gaps, so the roster leaves turn-load rows."""
        with self._lock:
            runs = [
                run
                for run in self._runs.values()
                if run.session.player_id == player_id
                and run.session.game_id == game_id
                and run.session.perspective == perspective
                and run.host_turn_number == turn_number
                and not run.session.cancel_token.is_cancelled()
            ]
        for run in runs:
            events = run.progress_tracker.leg_progress_events(
                persisted,
                host_turn_evidence_gaps=evidence_gaps,
            )
            for event in events:
                run.session.event_queue.put(event)
            if events:
                _wake_multiplex_for_session(run.session)

    def _binding_for_stream_locked(
        self,
        stream_token: str,
        *,
        query_context: AnalyticQueryContext,
    ) -> _FleetStreamOrchestratorBinding:
        """Install the stream's query context. Caller holds ``self._lock``.

        Does not register an orchestrator listener.
        """
        existing = self._stream_bindings.get(stream_token)
        if existing is not None:
            return existing
        if query_context is None:
            raise ValueError(
                "fleet table-stream admit requires AnalyticQueryContext; "
                "production must pass the TurnAnalyticService factory ctx"
            )
        binding = _FleetStreamOrchestratorBinding(
            orchestrator=get_compute_orchestrator(),
            query_context=query_context,
        )
        self._stream_bindings[stream_token] = binding
        return binding

    def _on_orchestrator_scope_outcome(
        self,
        snapshot: ScopeLifecycleSnapshot,
    ) -> None:
        scope = snapshot.scope
        if scope.analytic_id != ANALYTIC_ID:
            return
        if scope.turn == "*" or not isinstance(scope.turn, int):
            return
        if scope.player_id == "*" or not isinstance(scope.player_id, int):
            return
        # Whoever ended the node on purpose reschedules or tears down its row.
        if snapshot.is_intentional_abort:
            return

        with self._lock:
            matching_runs = [
                run
                for run in self._runs.values()
                if run.session.player_id == scope.player_id
                and run.session.game_id == scope.game_id
                and run.session.perspective == scope.perspective
                and scope.turn <= run.host_turn_number
            ]

        for run in matching_runs:
            session = run.session
            if snapshot.state == "failed":
                detail = (
                    str(snapshot.error)
                    if snapshot.error is not None
                    else "Fleet ledger materialization failed"
                )
                _emit_fleet_materialization_error(
                    session,
                    cancelled=session.cancel_token.is_cancelled(),
                    detail=detail,
                )
                continue
            if snapshot.state != "complete":
                continue
            paint = _persisted_ledger_from_result_wire_or_storage(
                scope,
                snapshot.result_wire,
                persistence=resolve_fleet_services(run.binding.query_context).persistence,
            )
            # Read after the reload so it reflects a cancel that lands during it.
            cancelled = session.cancel_token.is_cancelled()
            if paint is None:
                if defers_to_persistence(snapshot.result_wire):
                    # A satisfied ledger stopped being final before its wire was
                    # read; the delete or bump that did so wakes this row.
                    continue
                _emit_fleet_materialization_error(
                    session,
                    cancelled=cancelled,
                    detail="Fleet ledger materialization failed",
                )
                continue
            stream_events = _node_complete_stream_events(
                scope_turn=scope.turn,
                host_turn_number=run.host_turn_number,
                tracker=run.progress_tracker,
                paint=paint,
                session_turn=session.turn,
                cancelled=cancelled,
            )
            for event in stream_events:
                session.event_queue.put(event)
            if stream_events:
                _wake_multiplex_for_session(session)

    def _drop_active_stream_state_locked(self) -> None:
        """Cancel every run and drop every run and binding, so no accept submits.

        For a same-scope preempt, a scope change, an owner end and shutdown.
        Leaves the scope guard and the scheduler-lived ledger subscription alone.
        Caller holds ``self._lock``.
        """
        for run in self._runs.values():
            run.session.cancel_token.cancel()
        self._runs.clear()
        self._stream_bindings.clear()

    def _invalidate_retained_state_locked(self) -> None:
        self._drop_active_stream_state_locked()

    def host_turn_ledger_sessions(
        self,
        *,
        game_id: int,
        perspective: int,
        turn: int,
        player_id: int,
    ) -> tuple[FleetPlayerStreamSession, ...]:
        """Shell sessions whose host turn is the turn being written.

        Earlier hops of the walk write a different turn than the shell host turn,
        so they match nothing and do not change the tile spinner.
        """
        with self._lock:
            return tuple(
                run.session
                for run in self._runs.values()
                if run.root_scope.game_id == game_id
                and run.root_scope.perspective == perspective
                and run.root_scope.player_id == player_id
                and run.host_turn_number == turn
            )

    def on_ledger_write(self, notice: FleetLedgerWriteNotice) -> Callable[[], None]:
        """Publish ``writing: true`` and return the publish of ``writing: false``.

        The returned callable keeps the sessions captured for this attempt, so
        a run removed during the write still receives the end signal.
        """
        sessions = self.host_turn_ledger_sessions(
            game_id=notice.game_id,
            perspective=notice.perspective,
            turn=notice.turn,
            player_id=notice.player_id,
        )
        self._publish_ledger_write(sessions, writing=True)

        def _end() -> None:
            self._publish_ledger_write(sessions, writing=False)

        return _end

    def _publish_ledger_write(
        self,
        sessions: tuple[FleetPlayerStreamSession, ...],
        *,
        writing: bool,
    ) -> None:
        if not sessions:
            return
        event = fleet_ledger_write_event(writing=writing)
        for session in sessions:
            session.event_queue.put(event)
            _wake_multiplex_for_session(session)

    def _subscribe_to_ledger_writes(self) -> None:
        """Register once for this scheduler. Collection drops the registration."""
        scheduler_ref = weakref.ref(self)

        def _on_notice(notice: FleetLedgerWriteNotice) -> Callable[[], None]:
            scheduler = scheduler_ref()
            if scheduler is None:
                return _ignore_ledger_write_end
            return scheduler.on_ledger_write(notice)

        unregister = register_fleet_ledger_write_listener(_on_notice)
        self._unregister_ledger_write = unregister
        # ``unregister`` does not reference this scheduler, so finalization can
        # drop the listener after the last strong reference is gone.
        weakref.finalize(self, unregister)


def _ignore_ledger_write_end() -> None:
    return


def _emit_fleet_materialization_error(
    session: FleetPlayerStreamSession,
    *,
    cancelled: bool,
    detail: str,
) -> None:
    if not cancelled:
        session.event_queue.put(fleet_error_event(detail))
        _wake_multiplex_for_session(session)


def _persisted_ledger_from_result_wire_or_storage(
    scope: ComputeScope,
    result_wire: object | None,
    *,
    persistence: FleetSnapshotPersistenceService,
) -> PersistedLedgerPaint | None:
    """Resolve the saved ledger and its gaps from the outcome wire or durable persistence.

    The outcome wire carries the gaps the persist computed, so no mark is read
    here. Satisfaction short-circuit may complete with ``{}``; reload from
    ``persistence`` (the run's binding's) so the stream still emits progress
    instead of a false materialization error. A stored ledger counts only when
    it is ensure-final, so it has no gaps; with none, the listener paints
    nothing for a ``{}`` complete (:func:`defers_to_persistence`).
    """
    paint = persisted_ledger_paint_from_result_wire(result_wire)
    if paint is not None:
        return paint
    if scope.player_id == "*" or not isinstance(scope.player_id, int):
        return None
    if scope.turn == "*" or not isinstance(scope.turn, int):
        return None
    persisted = persistence.get_ledger(
        scope.game_id,
        scope.perspective,
        scope.turn,
        scope.player_id,
    )
    if persisted is not None and persistence.ledger_is_ensure_final(
        scope.game_id,
        scope.perspective,
        scope.turn,
        scope.player_id,
        persisted,
    ):
        return PersistedLedgerPaint(stored=persisted, evidence_gaps=frozenset())
    return None


def _wake_multiplex_for_session(session: FleetPlayerStreamSession) -> None:
    wake_fleet_table_stream_multiplex(
        FleetTableStreamScope(
            game_id=session.game_id,
            perspective=session.perspective,
            turn_number=session.turn.settings.turn,
        )
    )


def _node_complete_stream_events(
    *,
    scope_turn: int,
    host_turn_number: int,
    tracker: FleetLedgerWireProgressTracker,
    paint: PersistedLedgerPaint,
    session_turn: TurnInfo,
    cancelled: bool,
) -> tuple[dict[str, object], ...]:
    """Stream events for one completed fleet node under a run at ``host_turn_number``.

    An earlier-turn node is a walk leg and paints no gaps; the host turn's node
    paints ``paint.evidence_gaps``.
    """
    persisted = paint.stored
    if scope_turn < host_turn_number:
        if cancelled:
            return ()
        return tracker.leg_progress_events(persisted, host_turn_evidence_gaps=None)

    if scope_turn != host_turn_number:
        return ()

    if tracker.emitted_progress:
        return (
            *tracker.leg_progress_events(
                persisted,
                host_turn_evidence_gaps=paint.evidence_gaps,
            ),
            wire_materialized_complete_event(persisted),
        )

    if cancelled:
        return ()

    return wire_materialized_player_events(
        before=tracker.wire_before,
        persisted=persisted,
        host_turn=session_turn,
        evidence_gaps=paint.evidence_gaps,
    )


def publish_saved_host_turn_ledger(
    *,
    game_id: int,
    perspective: int,
    turn_number: int,
    player_id: int,
    persisted: PersistedFleetLedger,
    evidence_gaps: frozenset[EvidenceGapKind],
) -> None:
    """Tell an open roster that this turn's ledger file, with its gaps, replaced turn-load rows.

    ``evidence_gaps`` come from the ``put_ledger`` that saved ``persisted``.
    """
    scheduler = fleet_table_stream_scheduler_if_initialized()
    if scheduler is None:
        return
    scheduler.publish_saved_host_turn_ledger(
        game_id=game_id,
        perspective=perspective,
        turn_number=turn_number,
        player_id=player_id,
        persisted=persisted,
        evidence_gaps=evidence_gaps,
    )


_process_scheduler: FleetTableStreamScheduler | None = None
_process_scheduler_lock = threading.Lock()


def fleet_table_stream_scheduler_if_initialized() -> FleetTableStreamScheduler | None:
    """Return the process scheduler when already constructed (no lazy init)."""
    return _process_scheduler


def get_fleet_table_stream_scheduler() -> FleetTableStreamScheduler:
    global _process_scheduler
    with _process_scheduler_lock:
        if _process_scheduler is None:
            _process_scheduler = FleetTableStreamScheduler()
        return _process_scheduler


def reset_fleet_table_stream_scheduler_for_tests() -> None:
    """Shut down and drop the process-wide scheduler (tests only)."""
    global _process_scheduler
    from api.compute.runtime import reset_orchestrators_for_tests

    with _process_scheduler_lock:
        if _process_scheduler is not None:
            _process_scheduler.shutdown()
        _process_scheduler = None
    reset_orchestrators_for_tests()
