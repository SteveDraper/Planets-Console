"""TableStreamControllerBase: the fixed roster and the contained per-player re-admit."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import FrozenInstanceError, dataclass, field
from typing import Literal

import pytest
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.connect import AdmissionDispatch
from api.streaming.table_stream.controller_base import (
    AdmissionInstallMode,
    TableStreamControllerBase,
)


@dataclass(frozen=True)
class _Session:
    run_id: str


@dataclass(frozen=True)
class _ScheduledRow:
    session: _Session


def test_player_ids_cannot_be_reassigned_after_construction():
    controller = TableStreamControllerBase(stream_token="token", player_ids=(1, 2))

    with pytest.raises(FrozenInstanceError):
        controller.player_ids = (3,)

    assert controller.player_ids == (1, 2)


def test_scheduled_run_ids_are_in_roster_order_and_keep_the_scheduled_rows():
    controller = TableStreamControllerBase(stream_token="token", player_ids=(3, 1, 2))
    rows = {player_id: _ScheduledRow(_Session(f"run-{player_id}")) for player_id in (1, 3)}
    for player_id, row in rows.items():
        controller.register_scheduled_row(player_id, row)

    assert controller.scheduled_run_ids() == ("run-3", "run-1")
    assert controller.scheduled_rows == rows


def test_other_controller_state_stays_assignable():
    controller = TableStreamControllerBase(stream_token="token", player_ids=(1,))

    controller.pending_wire_events = [{"type": "x"}]

    assert controller.pending_wire_events == [{"type": "x"}]


class _RescheduleStepFailed(RuntimeError):
    pass


class _CancelToken:
    def __init__(self) -> None:
        self._is_cancelled = False

    def cancel(self) -> None:
        self._is_cancelled = True

    def is_cancelled(self) -> bool:
        return self._is_cancelled


@dataclass(frozen=True)
class _RunSession:
    run_id: str
    cancel_token: _CancelToken = field(default_factory=_CancelToken)


@dataclass(frozen=True)
class _PlayerRow:
    player_id: int
    session: _RunSession


@dataclass(frozen=True)
class _CachedComplete:
    """An admission that completes from the cache: wire only, no run."""


@dataclass(frozen=True)
class _Schedule:
    """An admission that registers a run."""


_Admission = _CachedComplete | _Schedule
_ReadmitStep = Literal["cancel", "dispatch", "submit"]


@dataclass(kw_only=True)
class _RecordingController(TableStreamControllerBase[_PlayerRow, _Admission]):
    """A controller over a fake scheduler that records each run's lifecycle.

    ``failing_steps`` names the re-admit step that raises for a player; ``during``
    runs a callback at a player's step, before the step raises or completes.
    """

    registered: list[str] = field(default_factory=list)
    submitted: list[str] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    failing_steps: dict[int, _ReadmitStep] = field(default_factory=dict)
    during: dict[tuple[int, _ReadmitStep], Callable[[], None]] = field(default_factory=dict)
    admissions: dict[int, _Admission] = field(default_factory=dict)
    is_scope_lost: bool = False
    failing_release: bool = False

    def _step(self, player_id: int, step: _ReadmitStep) -> None:
        callback = self.during.pop((player_id, step), None)
        if callback is not None:
            callback()
        if self.failing_steps.get(player_id) == step:
            del self.failing_steps[player_id]
            raise _RescheduleStepFailed(f"{step} failed for {player_id}")

    def cancel_run(self, run_id: str) -> None:
        player_id = int(run_id.split(":")[1])
        self.cancelled.append(run_id)
        if run_id in self.registered:
            self.registered.remove(run_id)
        self._step(player_id, "cancel")

    def resolve(self, player_id: int) -> _Admission:
        return self.admissions.get(player_id, _Schedule())

    def dispatch_admission(
        self, player_id: int, admission: _Admission
    ) -> AdmissionDispatch[_PlayerRow]:
        self._step(player_id, "dispatch")
        if isinstance(admission, _CachedComplete):
            return AdmissionDispatch(wire_events=({"type": "complete", "playerId": player_id},))
        if self.is_scope_lost:
            return AdmissionDispatch(schedule_failed=True)
        row = _PlayerRow(player_id, _RunSession(f"run:{player_id}:{uuid.uuid4()}"))
        self.registered.append(row.session.run_id)

        def submit() -> None:
            self._step(player_id, "submit")
            self.submitted.append(row.session.run_id)

        return AdmissionDispatch(
            wire_events=({"type": "prelude", "playerId": player_id},),
            scheduled=row,
            defer_submit=submit,
        )

    def readmit_failure_wire_events(
        self, player_id: int, error: Exception, installed: _PlayerRow | None
    ) -> tuple[dict[str, object], ...]:
        return ({"type": "error", "playerId": player_id, "detail": str(error)},)

    def admit_readmit_failure(self, installed: _PlayerRow) -> bool:
        return not installed.session.cancel_token.is_cancelled()

    def release_failed_readmit_run(self, run_id: str) -> None:
        self.released.append(run_id)
        if run_id in self.registered:
            self.registered.remove(run_id)
        if self.failing_release:
            raise _RescheduleStepFailed(f"release of {run_id} failed")

    def reschedule_player(self, player_id: int) -> bool:
        return self.reschedule_one(
            player_id, cancel_run_id=self.cancel_run, resolve_admission=self.resolve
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


_PLAYERS = (1, 2, 3)
_FAILING_PLAYER = 2


def _admitted_controller() -> _RecordingController:
    """A controller whose every player has been admitted once, with nothing pending."""
    controller = _RecordingController(stream_token="token", player_ids=_PLAYERS)
    assert controller.reschedule_every_player()
    controller.pending_wire_events.clear()
    controller.submitted.clear()
    return controller


def _reschedule(controller: _RecordingController, entry: str) -> bool:
    if entry == "one":
        return controller.reschedule_player(_FAILING_PLAYER)
    return controller.reschedule_every_player()


@pytest.mark.allows_contained_callback_errors
@pytest.mark.parametrize("entry", ["one", "all"])
@pytest.mark.parametrize("step", ["cancel", "dispatch", "submit"])
def test_a_failing_readmit_step_closes_only_that_row(entry: str, step: _ReadmitStep):
    controller = _admitted_controller()
    controller.failing_steps[_FAILING_PLAYER] = step

    assert _reschedule(controller, entry) is True

    errors = controller.errors()
    assert [(error["playerId"], error["detail"]) for error in errors] == [
        (_FAILING_PLAYER, f"{step} failed for {_FAILING_PLAYER}")
    ]
    others = (1, 3) if entry == "all" else ()
    assert sorted(int(run_id.split(":")[1]) for run_id in controller.submitted) == list(others)
    if step == "submit":
        failed_run_id = controller.run_id(_FAILING_PLAYER)
        assert stream_drain.is_closed(failed_run_id)
        assert controller.released == [failed_run_id]
    else:
        assert _FAILING_PLAYER not in controller.scheduled_rows
        assert controller.released == []
    assert controller.live_run_ids() == {controller.run_id(player_id) for player_id in (1, 3)}


@pytest.mark.allows_contained_callback_errors
def test_a_failing_release_of_a_stale_install_is_contained():
    controller = _admitted_controller()
    controller.failing_release = True
    controller.during[(_FAILING_PLAYER, "dispatch")] = lambda: controller.register_scheduled_row(
        _FAILING_PLAYER, _PlayerRow(_FAILING_PLAYER, _RunSession("run:2:newer"))
    )

    assert controller.reschedule_every_player() is True

    assert controller.errors() == []
    assert controller.run_id(_FAILING_PLAYER) == "run:2:newer"
    assert sorted(int(run_id.split(":")[1]) for run_id in controller.submitted) == [1, 3]


def _newer_run(controller: _RecordingController) -> None:
    assert controller.reschedule_player(_FAILING_PLAYER)


def _newer_cached_complete(controller: _RecordingController) -> None:
    controller.admissions[_FAILING_PLAYER] = _CachedComplete()
    assert controller.reschedule_player(_FAILING_PLAYER)


@pytest.mark.parametrize("replacement", [_newer_run, _newer_cached_complete])
def test_a_stale_attempt_closes_and_installs_nothing(replacement):
    controller = _admitted_controller()
    controller.during[(_FAILING_PLAYER, "dispatch")] = lambda: replacement(controller)
    replaced_run_id = controller.run_id(_FAILING_PLAYER)

    assert controller.reschedule_player(_FAILING_PLAYER) is True

    # The nested replacement's install stands; the outer dispatch registered a
    # run after it, found its attempt stale and released that run.
    assert controller.errors() == []
    replacement_row = controller.scheduled_rows.get(_FAILING_PLAYER)
    if replacement is _newer_cached_complete:
        assert replacement_row is None
        assert controller.pending_wire_events == [{"type": "complete", "playerId": _FAILING_PLAYER}]
    else:
        assert replacement_row is not None
        assert replacement_row.session.run_id != replaced_run_id
        assert controller.pending_wire_events == [{"type": "prelude", "playerId": _FAILING_PLAYER}]
        assert controller.submitted == [replacement_row.session.run_id]
    stale_run_ids = [
        run_id for run_id in controller.released if run_id.startswith(f"run:{_FAILING_PLAYER}:")
    ]
    assert len(stale_run_ids) == 1
    assert stale_run_ids[0] not in controller.submitted


@pytest.mark.allows_contained_callback_errors
def test_a_stale_attempt_whose_step_fails_pushes_no_error():
    controller = _admitted_controller()

    def replace_then_fail() -> None:
        _newer_cached_complete(controller)
        controller.failing_steps[_FAILING_PLAYER] = "dispatch"

    controller.during[(_FAILING_PLAYER, "dispatch")] = replace_then_fail

    assert controller.reschedule_player(_FAILING_PLAYER) is True

    assert controller.errors() == []
    assert controller.pending_wire_events == [{"type": "complete", "playerId": _FAILING_PLAYER}]


@pytest.mark.allows_contained_callback_errors
def test_a_cancel_without_a_new_attempt_keeps_a_failed_readmit_silent():
    controller = _admitted_controller()
    controller.during[(_FAILING_PLAYER, "submit")] = lambda: controller.scheduled_rows[
        _FAILING_PLAYER
    ].session.cancel_token.cancel()
    controller.failing_steps[_FAILING_PLAYER] = "submit"

    assert controller.reschedule_player(_FAILING_PLAYER) is True

    failed_run_id = controller.run_id(_FAILING_PLAYER)
    assert controller.errors() == []
    assert not stream_drain.is_closed(failed_run_id)
    assert controller.released == [failed_run_id]


def test_an_overtaken_reschedule_registers_no_run():
    controller = _admitted_controller()
    old_run_id = controller.run_id(_FAILING_PLAYER)
    controller.during[(_FAILING_PLAYER, "cancel")] = lambda: _newer_cached_complete(controller)
    registered_before = list(controller.registered)

    assert controller.reschedule_player(_FAILING_PLAYER) is True

    assert controller.cancelled == [old_run_id]
    assert controller.registered == [run_id for run_id in registered_before if run_id != old_run_id]
    assert controller.released == []
    assert controller.pending_wire_events == [{"type": "complete", "playerId": _FAILING_PLAYER}]


def test_reschedule_all_releases_dispatched_runs_and_returns_false_when_the_scope_is_lost():
    controller = _admitted_controller()
    registered_before = set(controller.registered)
    dispatched: list[str] = []

    def lose_scope() -> None:
        dispatched.extend(set(controller.registered) - registered_before)
        controller.is_scope_lost = True

    controller.during[(_FAILING_PLAYER, "dispatch")] = lose_scope

    assert controller.reschedule_every_player() is False

    assert len(dispatched) == 1
    assert controller.released == dispatched
    assert controller.scheduled_rows == {}
    assert controller.pending_wire_events == []
    assert controller.submitted == []


def test_reschedule_one_returns_false_when_the_scope_is_lost():
    controller = _admitted_controller()
    controller.is_scope_lost = True

    assert controller.reschedule_player(_FAILING_PLAYER) is False

    assert _FAILING_PLAYER not in controller.scheduled_rows
    assert controller.pending_wire_events == []


def test_a_connect_install_installs_the_row_only():
    controller = _RecordingController(stream_token="token", player_ids=(1,))
    with controller.stream_lock:
        attempt = controller._begin_attempt_locked(1)
    dispatch = controller.dispatch_admission(1, _Schedule())

    assert controller.install_admission_dispatch(
        attempt, dispatch, mode=AdmissionInstallMode.CONNECT
    )

    assert controller.scheduled_rows[1] is dispatch.scheduled
    assert controller.pending_wire_events == []
    assert controller.submitted == []


@pytest.mark.parametrize("mode", list(AdmissionInstallMode))
def test_a_stale_install_releases_its_own_run_and_installs_nothing(mode):
    controller = _RecordingController(stream_token="token", player_ids=(1,))
    with controller.stream_lock:
        attempt = controller._begin_attempt_locked(1)
        controller._begin_attempt_locked(1)
    dispatch = controller.dispatch_admission(1, _Schedule())

    assert not controller.install_admission_dispatch(attempt, dispatch, mode=mode)

    assert controller.scheduled_rows == {}
    assert controller.pending_wire_events == []
    assert controller.submitted == []
    assert controller.released == [dispatch.scheduled.session.run_id]
