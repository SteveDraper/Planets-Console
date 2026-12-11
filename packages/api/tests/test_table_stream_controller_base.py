"""TableStreamControllerBase: the fixed roster and the contained per-player re-admit."""

from __future__ import annotations

import traceback
from collections.abc import Iterable
from dataclasses import FrozenInstanceError, dataclass

import pytest
from api.models.game import TurnInfo
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.controller_base import (
    AdmissionInstallMode,
    TableStreamControllerBase,
)

from tests.table_stream_recording_controller import (
    UNREAD_HOST_TURN,
    CachedComplete,
    PlayerRow,
    ReadmitStep,
    RecordingController,
    RescheduleStepFailed,
    RunSession,
    Schedule,
    reload_unread_host_turn,
)
from tests.table_stream_test_helpers import install_scheduled_row, wake_rows


@dataclass(frozen=True)
class _Session:
    run_id: str


@dataclass(frozen=True)
class _ScheduledRow:
    session: _Session


def test_player_ids_cannot_be_reassigned_after_construction():
    controller = TableStreamControllerBase(
        stream_token="token",
        player_ids=(1, 2),
        turn=UNREAD_HOST_TURN,
        reload_host_turn=reload_unread_host_turn,
    )

    with pytest.raises(FrozenInstanceError):
        controller.player_ids = (3,)

    assert controller.player_ids == (1, 2)


def test_scheduled_run_ids_are_in_roster_order_and_keep_the_scheduled_rows():
    controller = TableStreamControllerBase(
        stream_token="token",
        player_ids=(3, 1, 2),
        turn=UNREAD_HOST_TURN,
        reload_host_turn=reload_unread_host_turn,
    )
    rows = {player_id: _ScheduledRow(_Session(f"run-{player_id}")) for player_id in (1, 3)}
    for player_id, row in rows.items():
        install_scheduled_row(controller, player_id, row)

    assert controller.scheduled_run_ids() == ("run-3", "run-1")
    assert controller.scheduled_rows == rows


def test_other_controller_state_stays_assignable():
    controller = TableStreamControllerBase(
        stream_token="token",
        player_ids=(1,),
        turn=UNREAD_HOST_TURN,
        reload_host_turn=reload_unread_host_turn,
    )

    controller.pending_wire_events = [{"type": "x"}]

    assert controller.pending_wire_events == [{"type": "x"}]


_PLAYERS = (1, 2, 3)
_FAILING_PLAYER = 2


def _admitted_controller() -> RecordingController:
    """A controller whose every player has been admitted once, with nothing pending."""
    controller = RecordingController(stream_token="token", player_ids=_PLAYERS)
    assert controller.reschedule_every_player()
    controller.pending_wire_events.clear()
    controller.submitted.clear()
    return controller


def _reschedule(controller: RecordingController, entry: str) -> bool:
    if entry == "one":
        return controller.reschedule_player(_FAILING_PLAYER)
    return controller.reschedule_every_player()


@pytest.mark.allows_contained_callback_errors
@pytest.mark.parametrize("entry", ["one", "all"])
@pytest.mark.parametrize("step", ["cancel", "dispatch", "submit"])
def test_a_failing_readmit_step_closes_only_that_row(entry: str, step: ReadmitStep):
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
    controller.during[(_FAILING_PLAYER, "dispatch")] = lambda: install_scheduled_row(
        controller, _FAILING_PLAYER, PlayerRow(_FAILING_PLAYER, RunSession("run:2:newer"))
    )

    assert controller.reschedule_every_player() is True

    assert controller.errors() == []
    assert controller.run_id(_FAILING_PLAYER) == "run:2:newer"
    assert sorted(int(run_id.split(":")[1]) for run_id in controller.submitted) == [1, 3]


def _newer_run(controller: RecordingController) -> None:
    assert controller.reschedule_player(_FAILING_PLAYER)


def _newer_cached_complete(controller: RecordingController) -> None:
    controller.admissions[_FAILING_PLAYER] = CachedComplete()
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


_RELOAD_ERROR = "the host turn is hidden"


def _fail_next_reload(controller: RecordingController) -> None:
    """Make the controller's next host-turn reload raise; later ones succeed."""

    def fail_once() -> TurnInfo:
        controller.reload_host_turn = reload_unread_host_turn
        raise RescheduleStepFailed(_RELOAD_ERROR)

    controller.reload_host_turn = fail_once


def _reload_errors(player_ids: Iterable[int]) -> list[dict[str, object]]:
    return [
        {"type": "error", "playerId": player_id, "detail": _RELOAD_ERROR}
        for player_id in player_ids
    ]


@pytest.mark.allows_contained_callback_errors
def test_a_wake_whose_first_row_fails_its_reload_still_readmits_the_second():
    controller = _admitted_controller()
    old_run_ids = [controller.run_id(1), controller.run_id(2)]
    _fail_next_reload(controller)

    wake_rows(controller, (1, 2))

    assert controller.errors() == _reload_errors([1])
    assert controller.cancelled == old_run_ids
    assert 1 not in controller.scheduled_rows
    assert controller.submitted == [controller.run_id(2)]


@pytest.mark.allows_contained_callback_errors
def test_reschedule_all_closes_every_row_when_the_reload_fails():
    controller = _admitted_controller()
    old_run_ids = [controller.run_id(player_id) for player_id in _PLAYERS]
    _fail_next_reload(controller)

    assert controller.reschedule_every_player() is True

    assert controller.errors() == _reload_errors(_PLAYERS)
    assert controller.cancelled == old_run_ids
    assert controller.scheduled_rows == {}
    assert controller.submitted == []


@pytest.mark.allows_contained_callback_errors
def test_each_row_raises_the_failed_reload_with_only_its_own_frames(monkeypatch):
    controller = _admitted_controller()
    close_failed_readmit = controller.close_failed_readmit
    traceback_depths: list[int] = []

    def record_depth(attempt, error, run_id):
        traceback_depths.append(len(traceback.extract_tb(error.__traceback__)))
        close_failed_readmit(attempt, error, run_id)

    monkeypatch.setattr(controller, "close_failed_readmit", record_depth)
    _fail_next_reload(controller)

    assert controller.reschedule_every_player() is True

    assert len(traceback_depths) == len(_PLAYERS)
    assert len(set(traceback_depths)) == 1


@pytest.mark.allows_contained_callback_errors
def test_a_readmit_whose_reload_fails_closes_a_row_connect_would_schedule(monkeypatch):
    controller = _admitted_controller()
    decided: list[int] = []

    def schedules(player_id: int) -> bool:
        decided.append(player_id)
        return True

    monkeypatch.setattr(controller, "connect_admission_schedules", schedules)
    _fail_next_reload(controller)

    controller.readmit_player(_FAILING_PLAYER)

    assert decided == [_FAILING_PLAYER]
    assert controller.errors() == _reload_errors([_FAILING_PLAYER])


def test_a_readmit_whose_reload_fails_keeps_a_row_connect_would_not_schedule(monkeypatch):
    controller = _admitted_controller()
    installed = controller.scheduled_rows[_FAILING_PLAYER]
    monkeypatch.setattr(controller, "connect_admission_schedules", lambda _player_id: False)
    _fail_next_reload(controller)

    controller.readmit_player(_FAILING_PLAYER)

    assert controller.errors() == []
    assert controller.cancelled == []
    assert controller.scheduled_rows[_FAILING_PLAYER] is installed


def test_a_failed_reload_overtaken_by_a_newer_attempt_pushes_no_error():
    controller = _admitted_controller()
    _fail_next_reload(controller)
    controller.during[(_FAILING_PLAYER, "cancel")] = lambda: _newer_cached_complete(controller)

    assert controller.reschedule_player(_FAILING_PLAYER) is True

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
    controller = RecordingController(stream_token="token", player_ids=(1,))
    with controller.stream_lock:
        attempt = controller._begin_attempt_locked(1)
    dispatch = controller.dispatch_admission(1, Schedule())

    assert controller.install_admission_dispatch(
        attempt, dispatch, mode=AdmissionInstallMode.CONNECT
    )

    assert controller.scheduled_rows[1] is dispatch.scheduled
    assert controller.pending_wire_events == []
    assert controller.submitted == []


@pytest.mark.parametrize("mode", list(AdmissionInstallMode))
def test_a_stale_install_releases_its_own_run_and_installs_nothing(mode):
    controller = RecordingController(stream_token="token", player_ids=(1,))
    with controller.stream_lock:
        attempt = controller._begin_attempt_locked(1)
        controller._begin_attempt_locked(1)
    dispatch = controller.dispatch_admission(1, Schedule())

    assert not controller.install_admission_dispatch(attempt, dispatch, mode=mode)

    assert controller.scheduled_rows == {}
    assert controller.pending_wire_events == []
    assert controller.submitted == []
    assert controller.released == [dispatch.scheduled.session.run_id]
