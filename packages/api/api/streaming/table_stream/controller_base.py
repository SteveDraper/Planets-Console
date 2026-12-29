"""Shared controller state for one multiplexed table NDJSON stream.

Lock invariant
--------------
Never hold ``stream_lock`` across cancel, ``dispatch_admission``, schedule, or
orchestrator submit/drain. Those paths may re-enter the controller (invalidation
→ reschedule, domain-event delivery) and ``stream_lock`` is not reentrant.

Safe choreography (see ``reschedule_one`` / ``reschedule_all`` /
``install_admission_dispatch`` / ``close_failed_readmit``):

1. Under lock: reload the host turn. A re-admit then decides, outside the
   lock, whether connect would schedule the row, and stops when it would not.
   After a failed reload it decides on the turn the stream already holds, so
   a row connect would finish from storage keeps its run and paint.
   Under lock: pop the player's scheduled row (or every row) and start one
   ``AdmissionAttempt`` per player. Connect starts its attempt
   with ``begin_connect_attempt``, only for a player no reschedule reached.
2. Outside lock: cancel the old runs; stop if a newer attempt has started;
   raise a failed reload's error; resolve admission and
   ``dispatch_admission`` (schedule).
3. Under lock again: ``install_admission_dispatch`` installs only while the
   attempt is still the player's latest. Outside the lock, a stale attempt
   releases its own run; a current one runs its admission submit
   (``run_admission_submit``), on the caller or, when its chain fill must
   fetch turns the caller may not, on the orchestrator's background lane.

Each player's re-admit (steps 2 and 3) runs contained. When a step raises,
or an admission submit fails on the lane, ``close_failed_readmit`` takes the
lock and, only while the attempt is still the latest and the analytic admits
the failure, pushes the analytic's terminal for the row, its error or a result
shown in the error's place, onto ``pending_wire_events`` and closes the
installed run's drain. The attempt's run is released outside the lock.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import FrozenInstanceError, dataclass, field
from enum import StrEnum
from functools import partial
from types import TracebackType
from typing import TYPE_CHECKING, Generic, NoReturn, Protocol, TypeVar

from api.callback_containment import run_contained
from api.exceptions import log_withheld_error
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.connect import AdmissionAttempt, AdmissionDispatch

if TYPE_CHECKING:
    from api.analytics.export_context import AnalyticQueryContext
    from api.models.game import TurnInfo

logger = logging.getLogger(__name__)

ScheduledT = TypeVar("ScheduledT")
AdmissionT = TypeVar("AdmissionT")


@dataclass(frozen=True)
class HostTurnReloadFailure:
    """A failed host-turn reload, raised in each row that one reschedule re-admits.

    ``origin`` is the traceback the reload left, so each row's raise carries
    the reload's frames and its own, not those of the rows raised before it.
    """

    error: Exception
    origin: TracebackType | None

    def raise_for_row(self) -> NoReturn:
        """Raise the reload's error from the reload's own traceback."""
        raise self.error.with_traceback(self.origin)


@dataclass(frozen=True)
class ReadmitFailureTerminal:
    """What a failed re-admit shows on its row.

    ``error_detail`` is the error text in ``wire_events``, or None when they show
    a result in the error's place.
    """

    wire_events: tuple[dict[str, object], ...]
    error_detail: str | None


class OnWalkStreamController(Protocol):
    """A live fleet or scoreboard stream controller, as an on-walk submit reads it.

    A controller with no query context has nothing to submit an on-walk with.
    """

    def reschedule_player(self, player_id: int) -> bool:
        """Cancel ``player_id``'s row run and re-admit it.

        A failed re-admit closes the row with an error instead of raising.
        Returns False only when the stream lost its scope.
        """
        ...

    def readmit_player(self, player_id: int) -> None:
        """Give ``player_id``'s row the admission a fresh connect would give it now.

        Runs connect's own admission decision under the stored setting. When
        it would schedule work, the row goes through ``reschedule_player``,
        which cancels the row's run (or a run holding its scope) and submits
        the row's on-walk; otherwise nothing is cancelled or painted, since
        a fresh connect would show the same stored result. Called on the
        player's on-walk thread when Backfill earlier turns turns on, never
        under ``stream_lock``.
        """
        ...

    def scheduled_run_ids(self) -> tuple[str, ...]:
        """Run ids of the stream's scheduled rows; a finished run stays until it is replaced."""
        ...

    @property
    def turn(self) -> TurnInfo: ...

    @property
    def player_ids(self) -> tuple[int, ...]: ...

    @property
    def query_context(self) -> AnalyticQueryContext | None: ...


@dataclass(frozen=True)
class RowReschedule(Generic[AdmissionT]):
    """How one reschedule of a player's row cancels and resolves.

    A controller builds one per reschedule, so hooks may share state for that
    reschedule only (for example, whether a cancel happened).

    ``active_run_id_for_player`` names a run to cancel when the player has no
    installed row: a run that no attempt of this controller owns and so no
    install releases, for example a background run that holds the player's scope.
    """

    cancel_run_id: Callable[[str], None]
    resolve_admission: Callable[[int], AdmissionT]
    active_run_id_for_player: Callable[[int], str | None] | None = None


class AdmissionInstallMode(StrEnum):
    """How ``install_admission_dispatch`` applies a current attempt's dispatch."""

    # Install the row only; connect yields the wires and holds the submit itself.
    CONNECT = "connect"
    # Install the row, push the wires to pending and run its admission submit.
    REDISPATCH = "redispatch"


@dataclass(kw_only=True)
class TableStreamControllerBase(Generic[ScheduledT, AdmissionT]):
    """Shared state for one stream.

    ``player_ids`` is the roster the stream was opened for. It is set once at
    construction and cannot be reassigned, so a lock-free liveness scan reads
    the same players the stream serves.

    ``turn`` is the host turn the rows are admitted from. Every reschedule
    replaces it with ``reload_host_turn``'s result, under ``stream_lock``, so
    an older read never overwrites a newer one. ``reload_host_turn`` reads the
    stored turn and fetches nothing.

    ``admission_attempts`` holds each player's latest attempt number. It is
    read and written only under ``stream_lock``.
    """

    stream_token: str
    player_ids: tuple[int, ...]
    turn: TurnInfo
    reload_host_turn: Callable[[], TurnInfo]
    scheduled_rows: dict[int, ScheduledT] = field(default_factory=dict)
    admission_attempts: dict[int, int] = field(default_factory=dict)
    pending_wire_events: list[dict[str, object]] = field(default_factory=list)
    stream_lock: threading.Lock = field(default_factory=threading.Lock)
    wake_multiplex: threading.Event = field(default_factory=threading.Event)

    def __setattr__(self, name: str, value: object) -> None:
        if name == "player_ids" and "player_ids" in self.__dict__:
            raise FrozenInstanceError("cannot assign to field 'player_ids'")
        super().__setattr__(name, value)

    def drain_pending_wire_events(self) -> list[dict[str, object]]:
        with self.stream_lock:
            pending = self.pending_wire_events
            self.pending_wire_events = []
            return pending

    def current_scheduled_rows(self) -> tuple[ScheduledT, ...]:
        with self.stream_lock:
            return tuple(self.scheduled_rows.values())

    def scheduled_run_ids(self) -> tuple[str, ...]:
        """Run ids of the roster's scheduled rows, in roster order; ``scheduled_rows`` is kept.

        A later ``reschedule_all`` still finds every row, so it can re-admit
        rows whose runs a caller cancelled from these ids.
        """
        with self.stream_lock:
            return self._scheduled_run_ids_locked()

    def begin_connect_attempt(self, player_id: int) -> AdmissionAttempt | None:
        """Start connect's attempt for the player; None when an attempt already started.

        Connect reaches each player once. A reschedule that reached the player
        first started its own attempt and owns that row, so connect skips it.
        """
        with self.stream_lock:
            if player_id in self.admission_attempts:
                return None
            return self._begin_attempt_locked(player_id)

    def dispatch_admission(
        self,
        player_id: int,
        admission: AdmissionT,
    ) -> AdmissionDispatch[ScheduledT]:
        raise NotImplementedError

    def connect_admission_schedules(self, player_id: int) -> bool:
        """Whether connect's admission of the player's row would schedule work now.

        False for a row connect would finish from what is stored (cached
        complete or immediate). Called outside ``stream_lock``.
        """
        raise NotImplementedError

    def row_reschedule(self) -> RowReschedule[AdmissionT]:
        """The hooks for one reschedule of a player's row."""
        raise NotImplementedError

    def reschedule_player(self, player_id: int) -> bool:
        """Cancel the player's row run and re-admit it; see ``reschedule_one``."""
        return self.reschedule_one(player_id, self.row_reschedule())

    def readmit_player(self, player_id: int) -> None:
        """Reschedule the row as ``reschedule_player`` does, only when connect would schedule it.

        One decision for every analytic, taken after the host-turn reload,
        so the decision and the reschedule read the same inputs: a row connect
        would finish from what is stored keeps its run and paint, so it stays
        what a fresh connect shows. When the reload fails, the decision reads
        the turn the stream already holds, so such a row is still kept; a row
        connect would schedule then closes with the reload's error, since
        nothing is admitted from a turn that could not be reloaded. A row
        connect would schedule is otherwise rescheduled
        as any other re-admit, cancel first, so a reschedule that lands between
        the decision and this one still leaves one live run.
        """
        self.reschedule_one(
            player_id, self.row_reschedule(), admits=self.connect_admission_schedules
        )

    def readmit_failure_terminal(
        self,
        player_id: int,
        error: Exception,
        installed: ScheduledT | None,
    ) -> ReadmitFailureTerminal:
        """The terminal a failed re-admit shows on the player's row: its error, or a result.

        ``installed`` is the attempt's installed row, or None when the attempt
        failed before installing one. Called under ``stream_lock``.
        """
        raise NotImplementedError

    def admit_readmit_failure(self, installed: ScheduledT) -> bool:
        """Whether the failed attempt's installed row still shows the error.

        False when its run was cancelled (an explicit cancel or the stream's end
        does not start an attempt), so the cancel stays silent. Called under
        ``stream_lock``; it must not re-enter the controller.
        """
        raise NotImplementedError

    def release_attempt_run(self, run_id: str) -> None:
        """Drop a run its attempt no longer wants: stale, failed or rolled back.

        Called outside ``stream_lock``.
        """
        raise NotImplementedError

    def install_admission_dispatch(
        self,
        attempt: AdmissionAttempt,
        dispatch: AdmissionDispatch[ScheduledT],
        *,
        mode: AdmissionInstallMode,
    ) -> bool:
        """Install ``dispatch`` while ``attempt`` is the player's latest; return whether it did.

        Installing never starts an attempt, so an attempt's own install never
        makes it stale. A stale attempt installs and pushes nothing, runs no
        submit and releases the run it dispatched. ``REDISPATCH`` also pushes
        the wires to pending and runs ``run_admission_submit`` outside the lock.
        """
        with self.stream_lock:
            is_current = self._is_latest_attempt_locked(attempt)
            if is_current:
                if dispatch.scheduled is not None:
                    self.scheduled_rows[attempt.player_id] = dispatch.scheduled
                if mode is AdmissionInstallMode.REDISPATCH:
                    self.pending_wire_events.extend(dispatch.wire_events)
        if not is_current:
            if dispatch.scheduled is not None:
                self._release_contained(self._run_id_for_scheduled_row(dispatch.scheduled))
            return False
        if mode is AdmissionInstallMode.REDISPATCH:
            self.wake_multiplex.set()
            self.run_admission_submit(attempt, dispatch)
        return True

    def run_admission_submit(
        self,
        attempt: AdmissionAttempt,
        dispatch: AdmissionDispatch[ScheduledT],
    ) -> None:
        """Run ``dispatch``'s admission submit for ``attempt``'s row; nothing when it has none.

        The accept runs through its orchestrator's ``run_deferring_turn_fetch``.
        On the caller its failure propagates: a re-admit's install step closes
        the row (``_run_readmit_step``), and connect raises to the stream. When
        its chain fill may not fetch on the caller, the accept runs again on the
        background lane, and a failure there closes the row through
        ``close_failed_readmit`` (ADR 0006 §2), for connect and re-admit alike,
        after logging what the row's error text withholds.
        The accept submits only while its run is still registered, so a row
        cancelled, detached or ended before it runs, here or on the lane,
        submits nothing.
        """
        admission_submit = dispatch.admission_submit
        if admission_submit is None:
            return
        admission_submit.orchestrator.run_deferring_turn_fetch(
            admission_submit.accept,
            on_deferred_failure=partial(
                self._close_failed_lane_submit, attempt, run_id=admission_submit.run_id
            ),
        )

    def _close_failed_lane_submit(
        self,
        attempt: AdmissionAttempt,
        error: Exception,
        run_id: str,
    ) -> None:
        """Close the row of a submit that failed on the lane, which does not log the failure."""
        log_withheld_error(
            logger,
            error,
            self.close_failed_readmit(attempt, error, run_id),
            context=f"Table stream submit for player {attempt.player_id} failed on the lane",
        )

    def close_failed_readmit(
        self,
        attempt: AdmissionAttempt,
        error: Exception,
        run_id: str | None,
    ) -> str | None:
        """Close a failed attempt's row; release the run it dispatched.

        Returns the error text the row was shown, or None when it was shown none:
        it was not closed, or the analytic showed a result in the error's place.

        Under ``stream_lock`` the row is closed only while ``attempt`` is still
        the player's latest and, when a row is installed, the analytic admits the
        failure. Closing pushes the analytic's terminal onto pending wire and closes
        the installed run's drain. ``run_id`` is the run the attempt dispatched,
        or None when it failed before dispatching one; it is released outside
        the lock whether or not the row was closed.
        """
        terminal: ReadmitFailureTerminal | None = None
        with self.stream_lock:
            if self._is_latest_attempt_locked(attempt):
                installed = self.scheduled_rows.get(attempt.player_id)
                if installed is None or self.admit_readmit_failure(installed):
                    terminal = self.readmit_failure_terminal(attempt.player_id, error, installed)
                    self._push_pending_terminal_locked(
                        terminal.wire_events,
                        close_run_ids=()
                        if installed is None
                        else (self._run_id_for_scheduled_row(installed),),
                    )
        if terminal is not None:
            self.wake_multiplex.set()
        if run_id is not None:
            self._release_contained(run_id)
        return None if terminal is None else terminal.error_detail

    def reschedule_one(
        self,
        player_id: int,
        reschedule: RowReschedule[AdmissionT],
        *,
        admits: Callable[[int], bool] | None = None,
    ) -> bool:
        """Cancel and re-admit one player as a new attempt, contained per player.

        After the host-turn reload, ``admits`` (called outside
        ``stream_lock``) may decline the player: then nothing is cancelled or
        painted. After a failed reload ``admits`` decides on the turn the
        stream already holds, and a declined row keeps its run and paint while
        the failure is logged. The installed row's run is cancelled up front;
        with no installed row, ``reschedule.active_run_id_for_player`` names a
        run to cancel instead.

        A failed reload of a row that is not declined, or a failure from the
        cancel through the submit, closes the row with an error instead of
        raising. Returns True when the row was re-admitted, declined, closed,
        or left to a newer attempt; False only when dispatch reports the stream
        lost its scope.
        """
        with self.stream_lock:
            reload_failure = self._refresh_host_turn_locked()
        if admits is not None and not admits(player_id):
            if reload_failure is not None:
                logger.warning(
                    "Host-turn reload failed; player %s keeps the row connect would not schedule",
                    player_id,
                    exc_info=reload_failure.error,
                )
            return True
        cancel_run_ids: list[str] = []
        with self.stream_lock:
            old_row = self.scheduled_rows.pop(player_id, None)
            if old_row is not None:
                cancel_run_ids.append(self._run_id_for_scheduled_row(old_row))
            elif reschedule.active_run_id_for_player is not None:
                active_run_id = reschedule.active_run_id_for_player(player_id)
                if active_run_id is not None:
                    cancel_run_ids.append(active_run_id)
            attempt = self._begin_attempt_locked(player_id)
        dispatch = self._dispatch_readmit(
            attempt,
            cancel_run_ids,
            reload_failure=reload_failure,
            cancel_run_id=reschedule.cancel_run_id,
            resolve_admission=reschedule.resolve_admission,
        )
        if dispatch is None:
            return True
        if dispatch.schedule_failed:
            return False
        self._install_readmit(attempt, dispatch)
        return True

    def reschedule_all(
        self,
        *,
        cancel_run_id: Callable[[str], None],
        resolve_admission: Callable[[int], AdmissionT],
    ) -> bool:
        """Cancel and re-admit every player, one contained attempt each.

        The host turn is reloaded once, every row popped and every attempt
        started in one hold. A failed reload closes every row. Each
        player's cancel and dispatch run, then each install; a failed player's
        row is closed and the others proceed. Returns True when every row was
        re-admitted, closed, or left to a newer attempt. False means dispatch
        reported the stream lost its scope: the runs already dispatched are
        released and no row is closed, because the stream is ending.
        """
        with self.stream_lock:
            reload_failure = self._refresh_host_turn_locked()
            old_run_ids = self._scheduled_rows_by_player_locked()
            attempts = tuple(self._begin_attempt_locked(player_id) for player_id in self.player_ids)

        dispatches: list[tuple[AdmissionAttempt, AdmissionDispatch[ScheduledT]]] = []
        for attempt in attempts:
            old_run_id = old_run_ids.get(attempt.player_id)
            dispatch = self._dispatch_readmit(
                attempt,
                () if old_run_id is None else (old_run_id,),
                reload_failure=reload_failure,
                cancel_run_id=cancel_run_id,
                resolve_admission=resolve_admission,
            )
            if dispatch is None:
                continue
            if dispatch.schedule_failed:
                for _, dispatched in dispatches:
                    if dispatched.scheduled is not None:
                        self._release_contained(
                            self._run_id_for_scheduled_row(dispatched.scheduled)
                        )
                return False
            dispatches.append((attempt, dispatch))

        for attempt, dispatch in dispatches:
            self._install_readmit(attempt, dispatch)
        return True

    def _refresh_host_turn_locked(self) -> HostTurnReloadFailure | None:
        """Reload ``turn``; return the failure, which leaves ``turn`` as it was.

        The caller hands the failure to ``_dispatch_readmit``, which closes the
        row with it. Caller holds ``stream_lock``.
        """
        try:
            self.turn = self.reload_host_turn()
        except Exception as error:
            return HostTurnReloadFailure(error, error.__traceback__)
        return None

    def _dispatch_readmit(
        self,
        attempt: AdmissionAttempt,
        cancel_run_ids: Iterable[str],
        *,
        reload_failure: HostTurnReloadFailure | None,
        cancel_run_id: Callable[[str], None],
        resolve_admission: Callable[[int], AdmissionT],
    ) -> AdmissionDispatch[ScheduledT] | None:
        """Cancel the old runs, then dispatch ``attempt`` unless a newer attempt started.

        Contained: a failure closes the row. ``reload_failure``, the failure
        of the reschedule's host-turn reload, is raised in place of the dispatch,
        so nothing is admitted from a turn that could not be reloaded. Returns
        None when the attempt failed or was overtaken, so it registered no run.
        """
        dispatch: AdmissionDispatch[ScheduledT] | None = None

        def cancel_and_dispatch() -> None:
            nonlocal dispatch
            for run_id in cancel_run_ids:
                cancel_run_id(run_id)
            with self.stream_lock:
                if not self._is_latest_attempt_locked(attempt):
                    return
            if reload_failure is not None:
                reload_failure.raise_for_row()
            admission = resolve_admission(attempt.player_id)
            dispatch = self.dispatch_admission(attempt.player_id, admission)

        if not self._run_readmit_step(attempt, cancel_and_dispatch, run_id=None):
            return None
        return dispatch

    def _install_readmit(
        self,
        attempt: AdmissionAttempt,
        dispatch: AdmissionDispatch[ScheduledT],
    ) -> None:
        """Install and submit ``dispatch`` contained; a failure closes the row."""
        scheduled = dispatch.scheduled
        run_id = None if scheduled is None else self._run_id_for_scheduled_row(scheduled)

        def install() -> None:
            self.install_admission_dispatch(attempt, dispatch, mode=AdmissionInstallMode.REDISPATCH)

        self._run_readmit_step(attempt, install, run_id=run_id)

    def _run_readmit_step(
        self,
        attempt: AdmissionAttempt,
        step: Callable[[], None],
        *,
        run_id: str | None,
    ) -> bool:
        """Run one step of ``attempt`` contained; on failure close the row. Returns success."""
        error = run_contained(step, "Table stream admission attempt")
        if error is None:
            return True
        self.close_failed_readmit(attempt, error, run_id)
        return False

    def _release_contained(self, run_id: str) -> None:
        """Release ``run_id``; a failure is logged, since the row's outcome is already decided."""
        run_contained(partial(self.release_attempt_run, run_id), "Table stream admission attempt")

    def _push_pending_terminal_locked(
        self,
        wires: Iterable[dict[str, object]],
        *,
        close_run_ids: Iterable[str],
    ) -> None:
        """Push a row's terminal wire onto pending and close the drains of ``close_run_ids``.

        Caller holds ``stream_lock`` and wakes the multiplex after releasing it.
        """
        self.pending_wire_events.extend(wires)
        for run_id in close_run_ids:
            stream_drain.close(run_id)

    def _begin_attempt_locked(self, player_id: int) -> AdmissionAttempt:
        """Start the player's next attempt. Caller holds ``stream_lock``."""
        number = self.admission_attempts.get(player_id, 0) + 1
        self.admission_attempts[player_id] = number
        return AdmissionAttempt(player_id=player_id, number=number)

    def _is_latest_attempt_locked(self, attempt: AdmissionAttempt) -> bool:
        """Whether no later attempt has started for the player. Caller holds ``stream_lock``."""
        return self.admission_attempts.get(attempt.player_id) == attempt.number

    def _scheduled_rows_by_player_locked(self) -> dict[int, str]:
        """Pop every scheduled row; return each player's run id. Caller holds ``stream_lock``."""
        run_ids = {
            player_id: self._run_id_for_scheduled_row(row)
            for player_id, row in self.scheduled_rows.items()
        }
        self.scheduled_rows.clear()
        return run_ids

    def _scheduled_run_ids_locked(self) -> tuple[str, ...]:
        """Run ids of the roster's scheduled rows, in roster order. Caller holds ``stream_lock``."""
        return tuple(
            self._run_id_for_scheduled_row(row)
            for row in (self.scheduled_rows.get(player_id) for player_id in self.player_ids)
            if row is not None
        )

    def _run_id_for_scheduled_row(self, row: ScheduledT) -> str:
        session = getattr(row, "session", None)
        if session is None:
            raise TypeError(f"scheduled row {row!r} has no session")
        run_id = getattr(session, "run_id", None)
        if not isinstance(run_id, str):
            raise TypeError(f"scheduled row session {session!r} has no run_id")
        return run_id
