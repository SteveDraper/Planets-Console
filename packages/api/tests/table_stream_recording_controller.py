"""A table-stream controller over a fake scheduler that records each run's lifecycle."""

from __future__ import annotations

import queue
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from api.compute.orchestrator import ComputeOrchestrator
from api.models.game import TurnInfo
from api.streaming.table_stream.connect import AdmissionDispatch, AdmissionSubmit
from api.streaming.table_stream.controller_base import (
    ReadmitFailureTerminal,
    RowReschedule,
    TableStreamControllerBase,
)

# For controllers whose test never reads the host turn; any use fails loudly.
UNREAD_HOST_TURN: TurnInfo = None  # type: ignore[assignment]


def reload_unread_host_turn() -> TurnInfo:
    return UNREAD_HOST_TURN


class RescheduleStepFailed(RuntimeError):
    pass


class CancelToken:
    def __init__(self) -> None:
        self._is_cancelled = False

    def cancel(self) -> None:
        self._is_cancelled = True

    def is_cancelled(self) -> bool:
        return self._is_cancelled


@dataclass(frozen=True)
class RunSession:
    run_id: str
    cancel_token: CancelToken = field(default_factory=CancelToken)
    event_queue: queue.Queue[dict[str, object]] = field(default_factory=queue.Queue)


@dataclass(frozen=True)
class PlayerRow:
    player_id: int
    session: RunSession


@dataclass(frozen=True)
class CachedComplete:
    """An admission that completes from the cache: wire only, no run."""


@dataclass(frozen=True)
class Schedule:
    """An admission that registers a run."""


Admission = CachedComplete | Schedule
ReadmitStep = Literal["cancel", "dispatch", "submit"]


@dataclass(kw_only=True)
class RecordingController(TableStreamControllerBase[PlayerRow, Admission]):
    """A controller over a fake scheduler that records each run's lifecycle.

    ``failing_steps`` names the re-admit step that raises for a player; ``during``
    runs a callback at a player's step, before the step raises or completes.
    """

    turn: TurnInfo = UNREAD_HOST_TURN
    reload_host_turn: Callable[[], TurnInfo] = reload_unread_host_turn
    registered: list[str] = field(default_factory=list)
    submitted: list[str] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    failing_steps: dict[int, ReadmitStep] = field(default_factory=dict)
    during: dict[tuple[int, ReadmitStep], Callable[[], None]] = field(default_factory=dict)
    admissions: dict[int, Admission] = field(default_factory=dict)
    is_scope_lost: bool = False
    failing_release: bool = False
    orchestrator: ComputeOrchestrator = field(
        default_factory=lambda: ComputeOrchestrator(compute_registry={})
    )

    def _step(self, player_id: int, step: ReadmitStep) -> None:
        callback = self.during.pop((player_id, step), None)
        if callback is not None:
            callback()
        if self.failing_steps.get(player_id) == step:
            del self.failing_steps[player_id]
            raise RescheduleStepFailed(f"{step} failed for {player_id}")

    def cancel_run(self, run_id: str) -> None:
        player_id = int(run_id.split(":")[1])
        self.cancelled.append(run_id)
        if run_id in self.registered:
            self.registered.remove(run_id)
        self._step(player_id, "cancel")

    def resolve(self, player_id: int) -> Admission:
        return self.admissions.get(player_id, Schedule())

    def dispatch_admission(
        self, player_id: int, admission: Admission
    ) -> AdmissionDispatch[PlayerRow]:
        self._step(player_id, "dispatch")
        if isinstance(admission, CachedComplete):
            return AdmissionDispatch(wire_events=({"type": "complete", "playerId": player_id},))
        if self.is_scope_lost:
            return AdmissionDispatch(schedule_failed=True)
        row = PlayerRow(player_id, RunSession(f"run:{player_id}:{uuid.uuid4()}"))
        self.registered.append(row.session.run_id)

        def submit() -> None:
            self._step(player_id, "submit")
            self.submitted.append(row.session.run_id)

        return AdmissionDispatch(
            wire_events=({"type": "prelude", "playerId": player_id},),
            scheduled=row,
            admission_submit=AdmissionSubmit(
                run_id=row.session.run_id, accept=submit, orchestrator=self.orchestrator
            ),
        )

    def readmit_failure_terminal(
        self, player_id: int, error: Exception, installed: PlayerRow | None
    ) -> ReadmitFailureTerminal:
        detail = str(error)
        return ReadmitFailureTerminal(
            ({"type": "error", "playerId": player_id, "detail": detail},), detail
        )

    def admit_readmit_failure(self, installed: PlayerRow) -> bool:
        return not installed.session.cancel_token.is_cancelled()

    def release_attempt_run(self, run_id: str) -> None:
        self.released.append(run_id)
        if run_id in self.registered:
            self.registered.remove(run_id)
        if self.failing_release:
            raise RescheduleStepFailed(f"release of {run_id} failed")

    def active_run_id(self, player_id: int) -> str | None:
        """The player's newest registered run, as a registry scope-holder lookup finds it.

        Models a lookup that can return a run no attempt of this controller
        owns, such as a background run that holds the scope.
        """
        for run_id in reversed(self.registered):
            if run_id.startswith(f"run:{player_id}:"):
                return run_id
        return None

    def row_reschedule(self) -> RowReschedule[Admission]:
        return RowReschedule(
            cancel_run_id=self.cancel_run,
            resolve_admission=self.resolve,
            active_run_id_for_player=self.active_run_id,
        )

    def reschedule_player_without_run_lookup(self, player_id: int) -> bool:
        return self.reschedule_one(
            player_id, RowReschedule(cancel_run_id=self.cancel_run, resolve_admission=self.resolve)
        )

    def reschedule_every_player(self) -> bool:
        return self.reschedule_all(cancel_run_id=self.cancel_run, resolve_admission=self.resolve)

    def run_id(self, player_id: int) -> str:
        return self.scheduled_rows[player_id].session.run_id

    def live_run_ids(self) -> set[str]:
        """Registered runs not yet cancelled or released."""
        return set(self.registered)

    def errors(self) -> list[dict[str, object]]:
        return [event for event in self.pending_wire_events if event["type"] == "error"]
