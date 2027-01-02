"""The step after Quit: recorded by ``stop_then``, run between the server's stop and the exit."""

from __future__ import annotations

import ctypes
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from api.console_installer import EarlierUpdates
from api.console_release import SemVer
from api.models.console_update import (
    ConsoleUpdateFailed,
    ConsoleUpdateFailureReason,
    ConsoleUpdateIdle,
)
from api.services.console_update_service import get_console_updater
from server.process_host import console_update_setup, native_windows, runtime
from server.process_host.runtime import ProcessHostSession, _run_as_primary
from server.process_host.single_instance import LOCK_FILE_NAME, SingleInstanceLock
from server.process_host.support import HostFailure

from tests.process_host_helpers import FakeUvicornServer, freeze_process_host, stub_primary_server

_WAIT_SECONDS = 10.0


def _no_action() -> None:
    return None


class TestStopThen:
    @pytest.fixture
    def session(self):
        return ProcessHostSession(port=8000, server=MagicMock())

    @pytest.fixture
    def quit_requests(self, monkeypatch):
        requests: list[str] = []
        monkeypatch.setattr(runtime, "_request_native_quit", lambda: requests.append("quit"))
        return requests

    def test_records_the_action_and_asks_for_the_normal_quit(self, session, quit_requests):
        session.stop_then(_no_action)

        assert session.after_stop is _no_action
        assert quit_requests == ["quit"]

    def test_is_refused_once_a_stop_has_begun(self, session, quit_requests):
        session.request_stop()

        with pytest.raises(RuntimeError, match="already stopping"):
            session.stop_then(_no_action)

        assert session.after_stop is None
        assert quit_requests == []

    def test_is_refused_while_another_action_waits(self, session, quit_requests):
        session.stop_then(_no_action)

        with pytest.raises(RuntimeError, match="already stopping"):
            session.stop_then(lambda: None)

        assert session.after_stop is _no_action

    def test_a_failed_quit_request_leaves_nothing_for_a_later_quit(self, session, monkeypatch):
        monkeypatch.setattr(
            runtime, "_request_native_quit", MagicMock(side_effect=OSError("no quit"))
        )

        with pytest.raises(OSError, match="no quit"):
            session.stop_then(_no_action)
        session.request_stop()

        assert session.after_stop is None

    def test_a_stop_that_begins_during_a_failing_quit_request_keeps_the_action(
        self, session, monkeypatch
    ):
        def quit_by_user_then_fail() -> None:
            session.request_stop()
            raise OSError("no quit")

        monkeypatch.setattr(runtime, "_request_native_quit", quit_by_user_then_fail)

        session.stop_then(_no_action)

        assert session.after_stop is _no_action

    def test_closes_the_host_window_on_windows(self, session, monkeypatch):
        messages: list[tuple[int, ...]] = []

        def post_message(*message: int) -> int:
            messages.append(message)
            return 1

        user32 = SimpleNamespace(PostMessageW=post_message)
        monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
        monkeypatch.setattr(native_windows, "_host_window", 42)
        monkeypatch.setattr(sys, "platform", "win32")

        session.stop_then(_no_action)

        assert messages == [(42, native_windows.WM_CLOSE, 0, 0)]
        assert session.after_stop is _no_action

    def test_is_refused_where_the_host_cannot_ask_for_a_quit(self, session, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")

        with pytest.raises(RuntimeError, match="linux"):
            session.stop_then(_no_action)

        assert session.after_stop is None


@dataclass
class _ServerThatRunsUntilStopped:
    events: list[str]
    _stopping: threading.Event = field(default_factory=threading.Event)

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        if name == "should_exit" and value:
            self._stopping.set()

    def run(self) -> None:
        assert self._stopping.wait(_WAIT_SECONDS)
        self.events.append("server stopped")


class _RecordingLock(SingleInstanceLock):
    def __init__(self, lock_path: Path, events: list[str]) -> None:
        super().__init__(lock_path)
        self._events = events

    def release(self) -> None:
        super().release()
        self._events.append("lock released")


class TestAfterTheNativeLoop:
    @pytest.fixture
    def events(self):
        return []

    @pytest.fixture
    def run_host(self, tmp_path, monkeypatch, events):
        """Run the host with a native loop that does what the test gives it."""
        stub_primary_server(
            monkeypatch, tmp_path, wait_for_health=lambda port: None, open_spa=lambda port: None
        )
        monkeypatch.setattr(
            runtime, "_build_uvicorn_server", lambda port: _ServerThatRunsUntilStopped(events)
        )
        monkeypatch.setattr(
            runtime, "show_failure_dialog", lambda text: events.append(f"dialog: {text}")
        )
        monkeypatch.setattr(
            runtime, "exit_without_interpreter_teardown", lambda code: events.append("exit")
        )
        lock = _RecordingLock(tmp_path / LOCK_FILE_NAME, events)
        assert lock.try_acquire()

        def run(native_loop) -> None:
            def loop(session: ProcessHostSession) -> None:
                monkeypatch.setattr(runtime, "_request_native_quit", session.request_stop)
                native_loop(session)

            monkeypatch.setattr(runtime, "_run_native_loop", loop)
            _run_as_primary(lock, tmp_path / "process-host.log")

        return run

    def test_the_action_runs_after_the_server_stops_and_before_the_lock_is_released(
        self, run_host, events
    ):
        run_host(lambda session: session.stop_then(lambda: events.append("exchange")))

        assert events == ["server stopped", "exchange", "lock released", "exit"]

    def test_nothing_is_imported_after_the_action(self, run_host, monkeypatch):
        modules: list[set[str]] = []
        monkeypatch.setattr(
            runtime,
            "exit_without_interpreter_teardown",
            lambda code: modules.append(set(sys.modules)),
        )

        run_host(lambda session: session.stop_then(lambda: modules.append(set(sys.modules))))

        before, after = modules
        assert after == before

    def test_a_failed_action_is_shown_before_the_lock_is_released(self, run_host, events):
        def fail() -> None:
            raise HostFailure("The update was not installed.")

        run_host(lambda session: session.stop_then(fail))

        assert events == [
            "server stopped",
            "dialog: The update was not installed.",
            "lock released",
            "exit",
        ]

    def test_an_unexpected_error_in_the_action_still_exits(self, run_host, events):
        def fail() -> None:
            raise ValueError("boom")

        run_host(lambda session: session.stop_then(fail))

        assert "boom" in events[1]
        assert events[2:] == ["lock released", "exit"]

    def test_a_quit_after_a_failed_restart_runs_no_action(self, run_host, events, monkeypatch):
        def fail_to_restart_then_quit(session: ProcessHostSession) -> None:
            monkeypatch.setattr(
                runtime, "_request_native_quit", MagicMock(side_effect=OSError("no quit"))
            )
            with pytest.raises(OSError, match="no quit"):
                session.stop_then(lambda: events.append("exchange"))
            session.request_stop()

        run_host(fail_to_restart_then_quit)

        assert events == ["server stopped", "lock released", "exit"]


@dataclass
class _InstallerWithLeftovers:
    events: list[str]
    leftovers: list[Path]
    undeletable: Path | None = None
    list_error: Exception | None = None
    failed_version: SemVer | None = None
    finished: threading.Event = field(default_factory=threading.Event)

    def earlier_updates(self) -> EarlierUpdates:
        self.events.append("listed")
        if self.list_error is not None:
            raise self.list_error
        return EarlierUpdates(tuple(self.leftovers), self.failed_version)

    def discard_workspace(self, workspace: Path) -> None:
        self.events.append(f"discarded {workspace.name}")
        if workspace == self.leftovers[-1]:
            self.finished.set()
        if workspace == self.undeletable:
            raise OSError("busy")


@dataclass
class _ServerThatRecordsServing(FakeUvicornServer):
    events: list[str]
    is_serving: threading.Event = field(default_factory=threading.Event)

    def run(self) -> None:
        self.events.append("serving")
        self.is_serving.set()


class TestLeftoversOfEarlierUpdates:
    @pytest.fixture
    def run_host_with(self, tmp_path, monkeypatch, stub_hard_exit, empty_updater_slot):
        def run(installer: _InstallerWithLeftovers) -> None:
            stub_primary_server(
                monkeypatch,
                tmp_path,
                wait_for_health=lambda port: installer.events.append("healthy"),
                open_spa=lambda port: None,
            )
            server = _ServerThatRecordsServing(installer.events)

            class ThreadStartedOnceServing(threading.Thread):
                """Serves before ``start`` returns, so that the order of events is fixed."""

                def start(self) -> None:
                    super().start()
                    assert server.is_serving.wait(_WAIT_SECONDS)

            monkeypatch.setattr(runtime.threading, "Thread", ThreadStartedOnceServing)
            monkeypatch.setattr(runtime, "_build_uvicorn_server", lambda port: server)
            freeze_process_host(
                monkeypatch,
                tmp_path,
                os_platform="darwin",
                program=tmp_path / "Planets Console",
                version=SemVer(0, 1, 9),
            )
            monkeypatch.setattr(console_update_setup, "_console_installer", lambda *args: installer)
            if installer.leftovers:
                monkeypatch.setattr(
                    runtime,
                    "_run_native_loop",
                    lambda session: installer.finished.wait(_WAIT_SECONDS),
                )
            _run_as_primary(MagicMock(), tmp_path / "process-host.log")

        return run

    def test_are_listed_before_serving_and_deleted_once_healthy(self, run_host_with):
        installer = _InstallerWithLeftovers([], [Path("first"), Path("second")])

        run_host_with(installer)

        assert installer.events == [
            "listed",
            "serving",
            "healthy",
            "discarded first",
            "discarded second",
        ]

    def test_one_that_cannot_be_deleted_does_not_keep_the_others(self, run_host_with):
        installer = _InstallerWithLeftovers(
            [], [Path("first"), Path("second")], undeletable=Path("first")
        )

        run_host_with(installer)

        assert installer.events[-1] == "discarded second"

    def test_a_failed_listing_does_not_stop_the_launch(self, run_host_with, stub_hard_exit):
        installer = _InstallerWithLeftovers([], [], list_error=PermissionError("denied"))

        run_host_with(installer)

        assert installer.events == ["listed", "serving", "healthy"]
        assert stub_hard_exit == [0]
        assert get_console_updater().state == ConsoleUpdateIdle()

    def test_an_update_that_was_not_installed_is_the_first_state(self, run_host_with):
        run_host_with(_InstallerWithLeftovers([], [], failed_version=SemVer(0, 1, 12)))

        state = get_console_updater().state
        assert isinstance(state, ConsoleUpdateFailed)
        assert state.version == SemVer(0, 1, 12)
        assert state.reason is ConsoleUpdateFailureReason.INSTALL_FAILED
