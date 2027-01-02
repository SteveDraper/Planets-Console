"""Console package launch contract: listen-then-open, start failure."""

from __future__ import annotations

import ctypes
import logging
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from api import config as api_config
from api.console_release import ConsolePlatform, SemVer
from api.exceptions import NotFoundError
from api.services.console_update_service import get_console_updater
from api.services.console_updater import ConsoleUpdater
from bff import config as bff_config
from server.package_identity import CONSOLE_PACKAGE_DISPLAY_NAME
from server.process_host import console_update_setup
from server.process_host.loopback import HealthWaitError
from server.process_host.macos_installer import MacosConsoleInstaller
from server.process_host.runtime import (
    TRACE_DUMP_ENV,
    ProcessHostSession,
    _arm_sigusr1_trace_dump,
    _configure_packaged_server,
    _run,
    _run_as_primary,
    _run_native_loop,
    exit_without_interpreter_teardown,
    main,
)
from server.process_host.support import HostFailure, show_failure_dialog
from server.process_host.windows_installer import WindowsConsoleInstaller

from tests.process_host_helpers import FakeUvicornServer, freeze_process_host, stub_primary_server


@pytest.fixture
def restore_layer_config():
    api_before = api_config._config
    bff_before = bff_config._config
    yield
    api_config._config = api_before
    bff_config._config = bff_before


def test_run_as_primary_opens_spa_only_after_health_on_loopback(
    tmp_path, monkeypatch, stub_hard_exit
):
    events: list[tuple[str, ...]] = []

    def wait_for_health(port, **_kwargs):
        events.append(("health", port))

    def open_spa(port):
        events.append(("open", port))

    class RecordingThread(threading.Thread):
        def start(self):
            events.append(("start",))
            super().start()

    stub_primary_server(
        monkeypatch,
        tmp_path,
        wait_for_health=wait_for_health,
        open_spa=open_spa,
    )
    monkeypatch.setattr("server.process_host.runtime.threading.Thread", RecordingThread)
    lock = MagicMock()
    log_path = tmp_path / "logs" / "process-host.log"

    assert _run_as_primary(lock, log_path) == 0

    lock.write_bound_port.assert_called_once_with(8123)
    lock.release.assert_called_once()
    assert events == [("start",), ("health", 8123), ("open", 8123)]
    assert stub_hard_exit == [0]


def test_run_as_primary_no_browser_skips_spa_open(tmp_path, monkeypatch, stub_hard_exit):
    events: list[tuple[str, ...]] = []

    def wait_for_health(port, **_kwargs):
        events.append(("health", port))

    def open_spa(port):
        events.append(("open", port))

    stub_primary_server(
        monkeypatch,
        tmp_path,
        wait_for_health=wait_for_health,
        open_spa=open_spa,
    )
    monkeypatch.setattr("server.process_host.runtime.sys.argv", ["process_host", "--no-browser"])
    lock = MagicMock()
    log_path = tmp_path / "logs" / "process-host.log"

    assert _run_as_primary(lock, log_path) == 0

    assert events == [("health", 8123)]
    assert stub_hard_exit == [0]


def test_run_as_primary_does_not_open_spa_when_health_never_succeeds(
    tmp_path, monkeypatch, stub_hard_exit
):
    opened: list[int] = []

    def wait_for_health(port, **_kwargs):
        raise HealthWaitError(f"Timed out waiting for GET http://127.0.0.1:{port}/health")

    stub_primary_server(
        monkeypatch,
        tmp_path,
        wait_for_health=wait_for_health,
        open_spa=opened.append,
    )
    lock = MagicMock()
    log_path = tmp_path / "logs" / "process-host.log"

    with pytest.raises(HostFailure, match="did not become ready") as caught:
        _run_as_primary(lock, log_path)

    assert opened == []
    assert stub_hard_exit == []
    lock.release.assert_not_called()
    assert str(log_path) in str(caught.value)
    assert "http://127.0.0.1:8123/health" in str(caught.value)


def test_trace_dump_unset_does_not_register(monkeypatch):
    monkeypatch.delenv(TRACE_DUMP_ENV, raising=False)
    registered: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        "server.process_host.runtime.faulthandler.register",
        lambda *args, **kwargs: registered.append((args, kwargs)),
    )

    _arm_sigusr1_trace_dump()

    assert registered == []


@pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="SIGUSR1 is Unix-only")
def test_trace_dump_registers_sigusr1_all_threads(tmp_path, monkeypatch, caplog):
    path = tmp_path / "python-tracebacks.txt"
    monkeypatch.setenv(TRACE_DUMP_ENV, str(path))
    registered: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        "server.process_host.runtime.faulthandler.register",
        lambda *args, **kwargs: registered.append((args, kwargs)),
    )

    with caplog.at_level(logging.INFO, logger="server.process_host"):
        _arm_sigusr1_trace_dump()

    assert len(registered) == 1
    args, kwargs = registered[0]
    assert args == (signal.SIGUSR1,)
    assert kwargs["all_threads"] is True
    dump_file = kwargs["file"]
    assert dump_file.name == str(path)
    assert dump_file.mode == "a"
    assert not dump_file.closed
    assert str(path) in caplog.text
    dump_file.close()


def test_run_as_primary_arms_trace_dump_before_native_loop(tmp_path, monkeypatch, stub_hard_exit):
    events: list[str] = []

    def wait_for_health(port, **_kwargs):
        return None

    stub_primary_server(
        monkeypatch,
        tmp_path,
        wait_for_health=wait_for_health,
        open_spa=lambda port: None,
    )
    monkeypatch.setattr("server.process_host.runtime.sys.argv", ["process_host", "--no-browser"])
    monkeypatch.setattr(
        "server.process_host.runtime._arm_sigusr1_trace_dump",
        lambda: events.append("arm"),
    )
    monkeypatch.setattr(
        "server.process_host.runtime._run_native_loop",
        lambda session: events.append("native"),
    )
    lock = MagicMock()
    log_path = tmp_path / "logs" / "process-host.log"

    assert _run_as_primary(lock, log_path) == 0

    assert events == ["arm", "native"]
    assert stub_hard_exit == [0]


def test_exit_without_interpreter_teardown_calls_os_exit(monkeypatch):
    exited: list[int] = []
    monkeypatch.setattr(
        "server.process_host.runtime.os._exit",
        lambda code: exited.append(code),
    )

    exit_without_interpreter_teardown(0)

    assert exited == [0]


def test_configure_packaged_server_storage_root_is_console_data_directory(
    tmp_path, monkeypatch, restore_layer_config
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".data").mkdir()
    (tmp_path / ".config.yaml").write_text(
        "api:\n  storage_backend: file\n  storage_root: ./.data\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "Library" / "Application Support" / CONSOLE_PACKAGE_DISPLAY_NAME
    monkeypatch.setattr(
        "server.console_data_directory.console_data_directory",
        lambda: data_dir,
    )

    _configure_packaged_server(8123)

    assert api_config.get_config().storage_backend == "file"
    assert api_config.get_config().storage_root == str(data_dir)
    assert api_config.get_config().storage_root != "./.data"


@pytest.mark.parametrize(
    ("os_platform", "console_platform", "installer_type"),
    [
        ("darwin", ConsolePlatform.MACOS_ARM64, MacosConsoleInstaller),
        ("win32", ConsolePlatform.WINDOWS_X64, WindowsConsoleInstaller),
    ],
)
def test_run_as_primary_installs_the_updater_before_serving_when_frozen(
    tmp_path,
    monkeypatch,
    stub_hard_exit,
    empty_updater_slot,
    os_platform,
    console_platform,
    installer_type,
):
    updaters_when_serving: list[ConsoleUpdater] = []
    stub_primary_server(
        monkeypatch, tmp_path, wait_for_health=lambda port: None, open_spa=lambda port: None
    )
    monkeypatch.setattr(
        FakeUvicornServer,
        "run",
        lambda _server: updaters_when_serving.append(get_console_updater()),
    )
    monkeypatch.setattr(console_update_setup, "console_data_directory", lambda: tmp_path)
    app_program = tmp_path / "Planets Console.app" / "Contents" / "MacOS" / "Planets Console"
    version = SemVer(0, 1, 9)
    freeze_process_host(
        monkeypatch, tmp_path, os_platform=os_platform, program=app_program, version=version
    )

    _run_as_primary(MagicMock(), tmp_path / "process-host.log")

    [updater] = updaters_when_serving
    assert updater.version == version
    assert updater.platform == console_platform
    assert isinstance(updater._installer, installer_type)


def test_run_as_primary_installs_no_updater_when_run_from_source(
    tmp_path, monkeypatch, stub_hard_exit, empty_updater_slot
):
    stub_primary_server(
        monkeypatch, tmp_path, wait_for_health=lambda port: None, open_spa=lambda port: None
    )

    _run_as_primary(MagicMock(), tmp_path / "process-host.log")

    with pytest.raises(NotFoundError):
        get_console_updater()


def test_main_shows_start_failure_and_returns_one(monkeypatch):
    shown: list[str] = []
    monkeypatch.setattr(
        "server.process_host.runtime._run",
        lambda: (_ for _ in ()).throw(HostFailure("Could not bind 127.0.0.1")),
    )
    monkeypatch.setattr(
        "server.process_host.runtime.show_failure_dialog",
        shown.append,
    )

    assert main() == 1
    assert shown == ["Could not bind 127.0.0.1"]


def test_main_unexpected_error_shows_dialog_pointing_at_data_folder(monkeypatch):
    shown: list[str] = []
    monkeypatch.setattr(
        "server.process_host.runtime._run",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr("server.process_host.runtime.show_failure_dialog", shown.append)

    assert main() == 1
    assert shown
    assert f"{CONSOLE_PACKAGE_DISPLAY_NAME} could not start" in shown[0]
    assert "boom" in shown[0]
    assert "data folder" in shown[0].lower()


def test_run_writes_support_log_under_data_directory_when_spa_missing(tmp_path, monkeypatch):
    root = logging.getLogger()
    before = list(root.handlers)
    monkeypatch.setattr("server.process_host.runtime.console_data_directory", lambda: tmp_path)
    monkeypatch.setattr(
        "server.process_host.runtime.apply_frontend_dist_env",
        lambda: tmp_path / "missing-spa",
    )
    try:
        with pytest.raises(HostFailure, match="web UI"):
            _run()
        log_path = tmp_path / "logs" / "process-host.log"
        assert log_path.is_file()
    finally:
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)
                handler.close()


def test_start_failure_macos_dialog_contract(monkeypatch):
    monkeypatch.setattr("server.process_host.support.sys.platform", "darwin")
    captured: dict[str, object] = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr("server.process_host.support.subprocess.run", fake_run)
    show_failure_dialog('Could not bind "loopback"')

    args = captured["args"]
    assert args[0] == "osascript"
    assert args[1] == "-e"
    script = args[2]
    assert f'with title "{CONSOLE_PACKAGE_DISPLAY_NAME}"' in script
    assert r"Could not bind \"loopback\"" in script
    assert 'buttons {"OK"}' in script
    assert 'default button "OK"' in script
    assert "with icon stop" in script
    assert captured["kwargs"]["capture_output"] is True


def test_a_dialog_that_nobody_answers_does_not_raise(monkeypatch):
    def time_out(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr("server.process_host.support.sys.platform", "darwin")
    monkeypatch.setattr("server.process_host.support.subprocess.run", time_out)

    show_failure_dialog("Could not bind 127.0.0.1")


def test_start_failure_windows_dialog_contract(monkeypatch):
    monkeypatch.setattr("server.process_host.support.sys.platform", "win32")
    called: dict[str, object] = {}

    class FakeUser32:
        @staticmethod
        def MessageBoxW(hwnd, text, caption, flags):
            called["args"] = (hwnd, text, caption, flags)
            return 1

    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=FakeUser32()),
        raising=False,
    )
    show_failure_dialog("Could not bind 127.0.0.1")

    assert called["args"] == (
        None,
        "Could not bind 127.0.0.1",
        CONSOLE_PACKAGE_DISPLAY_NAME,
        0x10,
    )


def test_an_unanswered_windows_dialog_returns_after_the_limit(monkeypatch, caplog):
    answered = threading.Event()
    monkeypatch.setattr("server.process_host.support.sys.platform", "win32")
    monkeypatch.setattr("server.process_host.support.FAILURE_DIALOG_LIMIT_SECONDS", 0.05)
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=SimpleNamespace(MessageBoxW=lambda *_: answered.wait(10))),
        raising=False,
    )

    show_failure_dialog("Could not bind 127.0.0.1")

    assert "Nobody closed" in caplog.text
    answered.set()


def test_macos_launch_runs_the_application_that_app_nap_leaves_alone(monkeypatch):
    class FakeNSObject:
        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

    application = MagicMock()
    session = ProcessHostSession(port=8000, server=MagicMock())
    monkeypatch.setattr("server.process_host.runtime.sys.platform", "darwin")
    monkeypatch.setitem(sys.modules, "objc", SimpleNamespace(super=super))
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSObject=FakeNSObject))
    monkeypatch.setattr(
        "server.process_host.native_macos.shared_dock_application", lambda: application
    )
    monkeypatch.setattr("server.process_host.native_macos._install_app_menu", MagicMock())
    monkeypatch.setattr("server.process_host.native_macos._KEEP_DELEGATE", [])

    _run_native_loop(session)

    application.run.assert_called_once_with()


def test_windows_launch_does_not_touch_macos_app_nap(monkeypatch):
    sessions: list[ProcessHostSession] = []
    session = ProcessHostSession(port=8000, server=MagicMock())
    shared_dock_application = MagicMock()
    monkeypatch.setattr("server.process_host.runtime.sys.platform", "win32")
    monkeypatch.setattr("server.process_host.native_windows.run_win32_loop", sessions.append)
    monkeypatch.setattr(
        "server.process_host.native_macos.shared_dock_application", shared_dock_application
    )

    _run_native_loop(session)

    assert sessions == [session]
    shared_dock_application.assert_not_called()
