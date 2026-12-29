"""Lifecycle controller for one scores-table inference NDJSON stream."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_domain_events import (
    InferenceStreamDomainEvent,
)
from api.analytics.military_score_inference.inference_stream_resolution import (
    stored_row_for_failed_rerun,
)
from api.analytics.military_score_inference.inference_stream_rows import (
    _TERMINAL_EVENT_TYPES,
    CachedCompleteRowAdmission,
    ImmediateRowAdmission,
    RowStreamAdmission,
    ScheduledInferenceRow,
    ScheduleRowAdmission,
    build_inference_row_plan,
    resolve_row_stream_admission,
    session_domain_event_to_wire_events,
    tag_inference_stream_event,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    attach_inference_table_stream,
    detach_inference_table_stream,
)
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    UNAVAILABLE_PRIOR_FLEET,
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.search_effort import SearchEffortLevel
from api.analytics.military_score_inference.tier_ladder_registration import (
    BackgroundRegistration,
    StreamBoundRegistration,
    SubmitDeferredRegistration,
    TierLadderRegistration,
)
from api.analytics.scoreboard_evidence import (
    annotate_scoreboard_paint,
    stored_scoreboard_prelude_event,
)
from api.exceptions import INTERNAL_ERROR_DETAIL, client_error_detail
from api.models.game import TurnInfo
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.streaming.table_stream.connect import AdmissionDispatch, AdmissionSubmit
from api.streaming.table_stream.controller_base import (
    ReadmitFailureTerminal,
    RowReschedule,
    TableStreamControllerBase,
)
from api.streaming.table_stream.row_stream_resolution import SoftTransition
from api.streaming.table_stream.row_stream_resolution_registry import (
    transition_soft_provisional,
)
from api.transport.inference_stream import (
    inference_error_event,
    inference_no_stored_row_event,
)


@dataclass(frozen=True)
class RegisteredInferenceRow:
    """The row a connect-path schedule registered, and how the scheduler registered it."""

    row: ScheduledInferenceRow
    registration: TierLadderRegistration


@dataclass(kw_only=True)
class InferenceTableStreamController(
    TableStreamControllerBase[ScheduledInferenceRow, RowStreamAdmission]
):
    """One open scores table stream.

    ``search_effort_level`` is the game's level when the stream opened. Every
    admission and run of the stream uses it, so a later change of the level applies
    to the next stream.
    """

    scope: InferenceStreamScope
    scheduler: InferenceRowScheduler
    game_id: int
    perspective: int
    search_effort_level: SearchEffortLevel
    load_scoreboard_turn: Callable[[int], TurnInfo | None] | None = None
    resolve_fleet_torp_resolution_for_player: (
        Callable[[int], PriorTurnFleetTorpResolution] | None
    ) = None
    export_services: Mapping[str, object] = field(default_factory=dict)
    persistence: InferenceRowPersistenceService | None = None
    query_context: AnalyticQueryContext | None = None

    def resolve_row_admission(
        self,
        player_id: int,
        *,
        force_schedule: bool = False,
        allows_rerun: bool = True,
    ) -> RowStreamAdmission:
        """The row's admission on the stream's turn.

        With ``allows_rerun`` false, a stored row that the stream's level could
        improve is finished like any other stored row.
        """
        return resolve_row_stream_admission(
            self.turn,
            player_id,
            game_id=self.game_id,
            perspective=self.perspective,
            turn_number=self.turn.settings.turn,
            load_scoreboard_turn=self.load_scoreboard_turn,
            persistence=self.persistence,
            force_schedule=force_schedule,
            query_context=self.query_context,
            rerun_below=self.search_effort_level if allows_rerun else None,
        )

    def schedule_player_row(
        self,
        player_id: int,
        admission: ScheduleRowAdmission,
    ) -> RegisteredInferenceRow:
        """Register this player's RowRun for this stream, solving the admission's score row.

        The score and turn come from ``admission``, never from ``self.turn``,
        which a host-turn reload can replace after admission resolved. A run
        registered in the background means this stream no longer owns the
        scope; ``dispatch_admission`` reports that as ``schedule_failed``.
        """
        fleet_resolution = (
            self.resolve_fleet_torp_resolution_for_player(player_id)
            if self.resolve_fleet_torp_resolution_for_player is not None
            else UNAVAILABLE_PRIOR_FLEET
        )
        plan = build_inference_row_plan(
            score=admission.score,
            turn=admission.turn,
            player_id=player_id,
            game_id=self.game_id,
            perspective=self.perspective,
            search_effort_level=self.search_effort_level,
            load_scoreboard_turn=self.load_scoreboard_turn,
            prior_fleet=fleet_resolution,
            export_services=self.export_services,
            query_context=self.query_context,
            persistence=self.persistence,
            improves_stored_row=admission.improves_stored_row,
        )
        registration = self.scheduler.enqueue_tier_ladder(
            plan.session,
            orchestration=plan.orchestration,
            stream_token=self.stream_token,
        )
        return RegisteredInferenceRow(
            row=ScheduledInferenceRow(player_id=player_id, session=plan.session),
            registration=registration,
        )

    def _deferred_schedule_dispatch(
        self,
        scheduled: ScheduledInferenceRow,
        prelude: dict[str, object],
        admission_submit: AdmissionSubmit | None,
    ) -> AdmissionDispatch[ScheduledInferenceRow]:
        """Paint whether a scoreboard row is stored, and defer the orchestrator accept.

        Connect yields ``wire_events`` before it runs ``admission_submit``. No
        stored row is the absent signal. A stored row is a non-terminal paint,
        then the run stays open through accept.
        """
        return AdmissionDispatch(
            wire_events=(tag_inference_stream_event(prelude, player_id=scheduled.player_id),),
            scheduled=scheduled,
            admission_submit=admission_submit,
        )

    def _schedule_admission_prelude(
        self,
        player_id: int,
        admission: ScheduleRowAdmission,
    ) -> dict[str, object]:
        """Absent signal when nothing is stored at the admission's turn; otherwise its paint."""
        painted = stored_scoreboard_prelude_event(
            persistence=self.persistence,
            query_context=self.query_context,
            game_id=self.game_id,
            perspective=self.perspective,
            settings=admission.turn.settings,
            player_id=player_id,
        )
        if painted is None:
            return inference_no_stored_row_event()
        return painted

    def _annotate_stored_complete(
        self,
        player_id: int,
        event: dict[str, object],
    ) -> dict[str, object]:
        return annotate_scoreboard_paint(
            event,
            persistence=self.persistence,
            query_context=self.query_context,
            game_id=self.game_id,
            perspective=self.perspective,
            settings=self.turn.settings,
            player_id=player_id,
        )

    def cancel_player_row(self, player_id: int) -> None:
        row = self.scheduled_rows.get(player_id)
        if row is not None:
            self.scheduler.cancel_run(row.session.run_id)

    def dispatch_admission(
        self,
        player_id: int,
        admission: RowStreamAdmission,
    ) -> AdmissionDispatch[ScheduledInferenceRow]:
        if isinstance(admission, ImmediateRowAdmission):
            return AdmissionDispatch(
                wire_events=tuple(
                    tag_inference_stream_event(
                        self._annotate_stored_complete(player_id, event),
                        player_id=player_id,
                    )
                    for event in admission.events
                ),
            )
        if isinstance(admission, CachedCompleteRowAdmission):
            if admission.event is not None:
                return AdmissionDispatch(
                    wire_events=(
                        tag_inference_stream_event(
                            self._annotate_stored_complete(player_id, admission.event),
                            player_id=player_id,
                        ),
                    ),
                )
            return AdmissionDispatch()
        # Fallible reads run before the scheduler registers a run.
        prelude = self._schedule_admission_prelude(player_id, admission)
        registered = self.schedule_player_row(player_id, admission)
        match registered.registration:
            case BackgroundRegistration():
                return AdmissionDispatch(schedule_failed=True)
            case SubmitDeferredRegistration():
                return self._deferred_schedule_dispatch(registered.row, prelude, None)
            case StreamBoundRegistration(admission_submit=admission_submit):
                return self._deferred_schedule_dispatch(registered.row, prelude, admission_submit)

    def readmit_failure_terminal(
        self,
        player_id: int,
        error: Exception,
        installed: ScheduledInferenceRow | None,
    ) -> ReadmitFailureTerminal:
        """The stored row when the failed attempt installed a re-run, else the error."""
        event = None if installed is None else stored_row_for_failed_rerun(installed.session)
        error_detail = None
        if event is None:
            error_detail = client_error_detail(error, INTERNAL_ERROR_DETAIL)
            event = inference_error_event(error_detail)
        tagged = tag_inference_stream_event(
            event,
            player_id=player_id,
            run_id=None if installed is None else installed.session.run_id,
        )
        return ReadmitFailureTerminal((tagged,), error_detail)

    def admit_readmit_failure(self, installed: ScheduledInferenceRow) -> bool:
        """Record the failed row ``SOFT_PROVISIONAL``, so a later durable outcome repaints it.

        A cancelled or hard-terminal row stays silent. An already-soft row was
        painted by an orphan's empty completion or a failed re-run's stored row,
        so the error is suppressed.
        """
        return transition_soft_provisional(installed.session.run_id) is SoftTransition.DELIVER

    def release_attempt_run(self, run_id: str) -> None:
        self.scheduler.detach_failed_readmit_run(run_id)

    def connect_admission_schedules(self, player_id: int) -> bool:
        """Whether connect's admission schedules the row against the controller's host turn.

        A re-admit asks after its reschedule's host-turn reload, so the
        decision reads the turn it reschedules on.
        """
        return isinstance(self.resolve_row_admission(player_id), ScheduleRowAdmission)

    def _active_run_id_for_player(self, player_id: int) -> str | None:
        active = self.scheduler.row_run_for_player(self.scope, player_id)
        if active is None:
            return None
        return active.session.run_id

    def row_reschedule(self) -> RowReschedule[RowStreamAdmission]:
        """Hooks that cancel the row's run or its scope's, and re-admit it.

        The re-admit never holds ``stream_lock`` across schedule.

        ``dispatch_admission`` may ``enqueue_tier_ladder`` / ``orchestrator.submit``, and
        fleet ledger persist can re-enter ``reschedule_player`` or
        ``deliver_domain_event``. Holding ``stream_lock`` across that path self-deadlocks
        on the non-reentrant lock, as it would for the fleet controller.

        Cancel runs outside ``stream_lock``: cancel aborts orchestrator scopes, and the
        node-complete listeners that drain runs call ``deliver_domain_event`` (needs this
        lock). Inside an active drain (a reschedule from a persist callback) those
        listeners run after this call returns, so the row is re-admitted first.

        After a cancel, re-admit with ``force_schedule`` so cached-complete
        does not skip ``force_fresh`` replace of the aborted orchestrator node.
        Immediate / skip admission still comes from ``resolve_row_admission``.
        """
        cancelled = False

        def cancel_run_id(run_id: str) -> None:
            nonlocal cancelled
            cancelled = True
            self.scheduler.cancel_run(run_id)

        return RowReschedule(
            cancel_run_id=cancel_run_id,
            resolve_admission=lambda pid: self.resolve_row_admission(pid, force_schedule=cancelled),
            active_run_id_for_player=self._active_run_id_for_player,
        )

    def push_admission_wire_terminal(self, session: InferenceRowStreamSession) -> bool:
        """Push immediate/cached admission wire for an empty peer complete.

        Used when ``tier_solve`` completes without a ``rowComplete`` payload but
        admission can still finish the multiplex row (skip / cached / immediate).
        The run has already ended, so a stored row finishes it even when the
        stream's level could improve that row.
        Returns True when client-visible terminal wire was delivered.
        """
        admission = self.resolve_row_admission(session.player_id, allows_rerun=False)
        if isinstance(admission, ScheduleRowAdmission):
            return False
        wires = self.dispatch_admission(session.player_id, admission).wire_events
        if not wires:
            return False
        self.push_row_terminal_wire(session, wires)
        return True

    def push_row_terminal_wire(
        self,
        session: InferenceRowStreamSession,
        wires: tuple[dict[str, object], ...],
    ) -> None:
        """Push ``session``'s terminal wire onto pending, tagged with its run; close its drain."""
        tagged = [
            tag_inference_stream_event(wire, player_id=session.player_id, run_id=session.run_id)
            for wire in wires
        ]
        with self.stream_lock:
            self._push_pending_terminal_locked(tagged, close_run_ids=(session.run_id,))
        self.wake_multiplex.set()

    def push_domain_event_pending_wire(
        self,
        session: InferenceRowStreamSession,
        event: InferenceStreamDomainEvent,
    ) -> None:
        """Append tagged domain-event wire to pending (drain-closed / upgrade path)."""
        with self.stream_lock:
            for wire in session_domain_event_to_wire_events(session, event):
                self.pending_wire_events.append(
                    tag_inference_stream_event(
                        wire,
                        player_id=session.player_id,
                        run_id=session.run_id,
                    )
                )
        self.wake_multiplex.set()

    def deliver_domain_event(
        self,
        session: InferenceRowStreamSession,
        event: InferenceStreamDomainEvent,
    ) -> None:
        """Deliver a domain event to this open multiplex (bound queue or pending wire).

        Bound rows enqueue on the session queue for multiplex drain. Unbound rows
        (a run that is not the player's installed row) push tagged wire onto
        ``pending_wire_events`` so the connect loop still yields terminals instead of
        staying preamble-only.
        """
        with self.stream_lock:
            scheduled = self.scheduled_rows.get(session.player_id)
            bound = scheduled is not None and scheduled.session.run_id == session.run_id
            if bound:
                session.event_queue.put(event)
            else:
                wires = [
                    tag_inference_stream_event(
                        wire,
                        player_id=session.player_id,
                        run_id=session.run_id,
                    )
                    for wire in session_domain_event_to_wire_events(session, event)
                ]
                if any(wire.get("type") in _TERMINAL_EVENT_TYPES for wire in wires):
                    # An unbound terminal finishes both the delivering session and the
                    # player's scheduled run, so multiplex stops waiting on that row.
                    self._push_pending_terminal_locked(
                        wires,
                        close_run_ids=(session.run_id,)
                        if scheduled is None
                        else (session.run_id, scheduled.session.run_id),
                    )
                else:
                    self.pending_wire_events.extend(wires)
        self.wake_multiplex.set()

    def cancel_all_rows_queued(self) -> None:
        """Cancel every scheduled row's run with a queued abort, keeping ``scheduled_rows``.

        Cancels through this stream's scheduler, the one
        :meth:`reschedule_all_rows` re-admits through.
        """
        for run_id in self.scheduled_run_ids():
            self.scheduler.cancel_run_queued(run_id)

    def reschedule_all_rows(self, *, force_schedule: bool = False) -> bool:
        """Cancel and re-admit every row; schedule/submit outside ``stream_lock``."""
        return self.reschedule_all(
            cancel_run_id=self.scheduler.cancel_run,
            resolve_admission=lambda player_id: self.resolve_row_admission(
                player_id,
                force_schedule=force_schedule,
            ),
        )

    def attach(self) -> None:
        attach_inference_table_stream(self)

    def detach(self) -> None:
        detach_inference_table_stream(self.stream_token)
