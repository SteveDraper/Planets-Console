"""Lifecycle controller for one fleet table NDJSON stream."""

from __future__ import annotations

from dataclasses import dataclass

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.fleet_table_player_run import ScheduledFleetPlayer
from api.analytics.fleet.fleet_table_stream_registry import (
    attach_fleet_table_stream,
    detach_fleet_table_stream,
)
from api.analytics.fleet.fleet_table_stream_rows import (
    CachedCompletePlayerAdmission,
    PlayerStreamAdmission,
    RosterThenScheduleAdmission,
    resolve_player_stream_admission,
    schedule_fleet_player_run,
    tag_fleet_table_stream_event,
)
from api.analytics.fleet.fleet_table_stream_scheduler import FleetTableStreamScheduler
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.injected_services import FleetComputeServices
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.exceptions import INTERNAL_ERROR_DETAIL, client_error_detail
from api.streaming.table_stream.connect import AdmissionDispatch
from api.streaming.table_stream.controller_base import (
    ReadmitFailureTerminal,
    RowReschedule,
    TableStreamControllerBase,
)
from api.transport.fleet_table_stream import fleet_error_event


@dataclass(kw_only=True)
class FleetTableStreamController(
    TableStreamControllerBase[ScheduledFleetPlayer, PlayerStreamAdmission]
):
    """Fleet table-stream controller.

    Fleet uses hard terminals only -- never soft-provisional stream resolution
    triggers or ``stream_drain.reopen_if_soft``.
    """

    scope: FleetTableStreamScope
    scheduler: FleetTableStreamScheduler
    fleet_services: FleetComputeServices
    persistence: FleetSnapshotPersistenceService
    query_context: AnalyticQueryContext

    def _tagged_events(
        self,
        events: tuple[dict[str, object], ...],
        player_id: int,
    ) -> tuple[dict[str, object], ...]:
        return tuple(tag_fleet_table_stream_event(event, player_id=player_id) for event in events)

    def dispatch_admission(
        self,
        player_id: int,
        admission: PlayerStreamAdmission,
    ) -> AdmissionDispatch[ScheduledFleetPlayer]:
        """Dispatch ``admission``; a scheduled one registers its run last.

        The run's turn comes from ``admission``, never from ``self.turn``, which a
        host-turn reload can replace after admission resolved. Registration is
        the last fallible step, so a failure leaves no run.
        """
        if isinstance(admission, CachedCompletePlayerAdmission):
            return AdmissionDispatch(
                wire_events=self._tagged_events(admission.events, player_id),
            )
        prelude: tuple[dict[str, object], ...] = ()
        if isinstance(admission, RosterThenScheduleAdmission):
            prelude = self._tagged_events(admission.events, player_id)
        registration = schedule_fleet_player_run(
            self.scheduler,
            turn=admission.turn,
            player_id=player_id,
            game_id=self.fleet_services.game_id,
            perspective=self.fleet_services.perspective,
            fleet_services=self.fleet_services,
            persistence=self.persistence,
            stream_token=self.stream_token,
            query_context=self.query_context,
        )
        if registration is None:
            return AdmissionDispatch(schedule_failed=True)
        return AdmissionDispatch(
            wire_events=prelude,
            scheduled=ScheduledFleetPlayer(player_id=player_id, session=registration.session),
            admission_submit=registration.admission_submit,
        )

    def readmit_failure_terminal(
        self,
        player_id: int,
        error: Exception,
        installed: ScheduledFleetPlayer | None,
    ) -> ReadmitFailureTerminal:
        """The error terminal; it names no run, since the base closes the installed drain."""
        error_detail = client_error_detail(error, INTERNAL_ERROR_DETAIL)
        tagged = tag_fleet_table_stream_event(fleet_error_event(error_detail), player_id=player_id)
        return ReadmitFailureTerminal((tagged,), error_detail)

    def admit_readmit_failure(self, installed: ScheduledFleetPlayer) -> bool:
        """False when the run's token is cancelled: fleet's cancel record is the token."""
        return not installed.session.cancel_token.is_cancelled()

    def release_attempt_run(self, run_id: str) -> None:
        self.scheduler.cancel_player_run(run_id)

    def resolve_player_admission(
        self,
        player_id: int,
        *,
        force_schedule: bool = False,
    ) -> PlayerStreamAdmission:
        """The player's admission as connect resolves it; connect and every re-admit call this."""
        turn = self.turn
        return resolve_player_stream_admission(
            self.persistence,
            game_id=self.fleet_services.game_id,
            perspective=self.fleet_services.perspective,
            turn_number=turn.settings.turn,
            player_id=player_id,
            turn=turn,
            force_schedule=force_schedule,
        )

    def connect_admission_schedules(self, player_id: int) -> bool:
        """Whether connect would schedule the player: no ledger, or one that is not ensure-final."""
        admission = self.resolve_player_admission(player_id)
        return not isinstance(admission, CachedCompletePlayerAdmission)

    def row_reschedule(self) -> RowReschedule[PlayerStreamAdmission]:
        """Hooks that cancel the player's installed run and re-admit it, unforced.

        The re-admit never holds ``stream_lock`` across schedule.

        Only the installed row's run is cancelled up front. Every fleet run
        belongs to an attempt, so a run from an overtaken attempt is released
        by that attempt's own install.

        ``dispatch_admission`` may ``orchestrator.submit``, and scores persist can
        re-enter ``reschedule_player`` via invalidation. Holding ``stream_lock``
        across that path self-deadlocks (non-reentrant ``Lock``).
        """
        return RowReschedule(
            cancel_run_id=self.scheduler.cancel_player_run,
            resolve_admission=self.resolve_player_admission,
        )

    def reschedule_all_players(self, *, force_schedule: bool = False) -> bool:
        """Cancel and re-admit every player; schedule/submit outside ``stream_lock``."""
        return self.reschedule_all(
            cancel_run_id=self.scheduler.cancel_player_run,
            resolve_admission=lambda player_id: self.resolve_player_admission(
                player_id,
                force_schedule=force_schedule,
            ),
        )

    def attach(self) -> None:
        attach_fleet_table_stream(self)

    def detach(self) -> None:
        detach_fleet_table_stream(self.stream_token)
