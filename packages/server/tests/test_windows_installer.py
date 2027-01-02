"""Handing an update to the Windows setup program, with Windows itself replaced."""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest
from api.console_installer import ConsoleInstallError, EarlierUpdates
from api.console_release import SemVer
from api.github_releases import release_page_url
from api.models.console_update import ConsoleUpdateFailureReason
from api_test_support.console_installer_contract import ConsoleInstallerContract
from server.process_host import disk_space
from server.process_host.support import HostFailure
from server.process_host.windows_installer import (
    WindowsConsoleInstaller,
    environment_without_app,
    setup_command,
)

_INSTALLED_VERSION = SemVer(0, 1, 13)
_NEW_VERSION = SemVer(0, 1, 14)
_APP_CONTENT_SIZE = 1000


@dataclass
class _FakeWindows:
    """What the installer asks of Windows, and of the process host."""

    registered_folder: Path | None
    start_error: OSError | None = None
    events: list[str] = field(default_factory=list)
    started: list[tuple[list[str], Mapping[str, str], Path]] = field(default_factory=list)
    after_stop: list = field(default_factory=list)

    def clear_dll_directory(self) -> None:
        self.events.append("DLL folder cleared")

    def start_process(self, command, environment, working_directory) -> None:
        self.events.append("setup started")
        if self.start_error is not None:
            raise self.start_error
        self.started.append((command, environment, working_directory))


@pytest.fixture
def app_folder(tmp_path) -> Path:
    folder = tmp_path / "Programs" / "Planets Console"
    folder.mkdir(parents=True)
    (folder / "Planets Console.exe").write_bytes(b"x" * _APP_CONTENT_SIZE)
    return folder


@pytest.fixture
def data_directory(tmp_path) -> Path:
    folder = tmp_path / "Planets Console data"
    (folder / "logs").mkdir(parents=True)
    return folder


@pytest.fixture
def setup_log(data_directory) -> Path:
    return data_directory / "logs" / "setup.log"


@pytest.fixture
def windows(app_folder) -> _FakeWindows:
    return _FakeWindows(registered_folder=app_folder)


@pytest.fixture
def windows_installer(app_folder, data_directory, setup_log, windows) -> WindowsConsoleInstaller:
    return WindowsConsoleInstaller(
        installed_exe=app_folder / "Planets Console.exe",
        installed_version=_INSTALLED_VERSION,
        data_directory=data_directory,
        setup_log=setup_log,
        stop_then=windows.after_stop.append,
        read_installed_folder=lambda: windows.registered_folder,
        clear_dll_directory=windows.clear_dll_directory,
        start_process=windows.start_process,
    )


@pytest.fixture
def installer(windows_installer) -> WindowsConsoleInstaller:
    return windows_installer


class TestWindowsConsoleInstaller(ConsoleInstallerContract):
    @pytest.fixture
    def installer(self, windows_installer):
        return windows_installer

    @pytest.fixture
    def refusing_installer(self, installer, windows):
        windows.registered_folder = None
        return installer


class TestOpenWorkspace:
    def _refusal(self, installer) -> ConsoleUpdateFailureReason:
        with pytest.raises(ConsoleInstallError) as caught:
            installer.open_workspace()
        return caught.value.reason

    def test_a_copy_that_setup_did_not_install_is_refused(self, installer, windows, tmp_path):
        other = tmp_path / "other"
        other.mkdir()
        for registered_folder in (None, other, tmp_path / "missing"):
            windows.registered_folder = registered_folder
            assert self._refusal(installer) is ConsoleUpdateFailureReason.NOT_INSTALLED

    def test_another_spelling_of_the_installed_folder_is_the_same(
        self, installer, windows, app_folder
    ):
        windows.registered_folder = app_folder / ".." / app_folder.name
        assert installer.open_workspace().is_dir()

    def test_needs_free_space_for_twice_the_installed_app(self, installer, monkeypatch):
        free = SimpleNamespace(free=2 * _APP_CONTENT_SIZE)
        monkeypatch.setattr(disk_space.shutil, "disk_usage", lambda path: free)
        installer.discard_workspace(installer.open_workspace())

        free.free -= 1
        assert self._refusal(installer) is ConsoleUpdateFailureReason.DISK_FULL


class TestRestart:
    @pytest.fixture
    def workspace(self, installer) -> Path:
        return installer.open_workspace()

    @pytest.fixture
    def setup(self, workspace) -> Path:
        setup = workspace / "setup.exe"
        setup.write_bytes(b"setup")
        return setup

    @pytest.fixture
    def update(self, installer, setup, workspace):
        return installer.prepare(setup, _NEW_VERSION, workspace)

    @pytest.fixture
    def start_setup(self, update, windows):
        """The step that the host runs after the server has stopped."""
        update.restart()
        [action] = windows.after_stop
        return action

    def test_starts_nothing_before_the_server_has_stopped(self, start_setup, windows, installer):
        assert windows.events == []
        assert installer.earlier_updates().failed_version is None

    def test_is_refused_when_the_setup_program_is_gone(self, update, setup, windows):
        setup.unlink()
        with pytest.raises(ConsoleInstallError) as caught:
            update.restart()
        assert caught.value.reason is ConsoleUpdateFailureReason.RESTART_FAILED
        assert windows.after_stop == []

    def test_starts_setup_outside_the_app_and_its_workspace(
        self, start_setup, windows, setup, setup_log, app_folder, data_directory, installer
    ):
        setup_log.write_text("log of an earlier update")
        start_setup()

        assert windows.events == ["DLL folder cleared", "setup started"]
        [(command, environment, working_directory)] = windows.started
        exe = app_folder / "Planets Console.exe"
        assert command == setup_command(setup, log=setup_log, relaunch=exe)
        assert environment["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
        assert working_directory == data_directory
        assert not setup_log.exists()
        assert installer.earlier_updates().failed_version == _NEW_VERSION

    def test_a_log_that_another_setup_holds_starts_nothing(
        self, start_setup, windows, setup_log, installer
    ):
        # Stands in for a file in use, which only Windows refuses to delete.
        setup_log.mkdir()
        with pytest.raises(HostFailure, match="Another setup may still be running"):
            start_setup()
        assert windows.events == []
        assert installer.earlier_updates().failed_version is None

    def test_a_marker_that_cannot_be_written_starts_nothing(self, start_setup, windows, workspace):
        shutil.rmtree(workspace)
        with pytest.raises(HostFailure, match="current version is unchanged"):
            start_setup()
        assert windows.events == []

    def test_a_setup_that_cannot_start_is_reported_now_and_at_the_next_launch(
        self, start_setup, windows, installer
    ):
        windows.start_error = PermissionError("blocked")
        with pytest.raises(HostFailure, match="blocked") as caught:
            start_setup()
        assert release_page_url(_NEW_VERSION) in str(caught.value)
        assert installer.earlier_updates().failed_version == _NEW_VERSION


class TestEarlierUpdates:
    @pytest.fixture
    def leave_marker(self, installer):
        def leave(text: str) -> Path:
            marker = installer.open_workspace() / "setup-started"
            marker.write_text(text)
            return marker

        return leave

    def test_nothing_on_a_first_launch(self, installer):
        assert installer.earlier_updates() == EarlierUpdates()

    @pytest.mark.parametrize(
        ("markers", "failed_version"),
        [
            pytest.param(["0.1.14\n"], SemVer(0, 1, 14), id="newer"),
            pytest.param(["0.1.13\n"], None, id="installed"),
            pytest.param(["0.1.12\n"], None, id="older"),
            pytest.param(["0.1.14\n", "0.1.16\n", "0.1.9\n"], SemVer(0, 1, 16), id="several"),
            pytest.param(["", "0.1.14\n"], SemVer(0, 1, 14), id="one unreadable"),
        ],
    )
    def test_a_marker_newer_than_this_version_is_a_failed_install(
        self, installer, leave_marker, markers, failed_version
    ):
        for text in markers:
            leave_marker(text)
        earlier = installer.earlier_updates()
        assert earlier.failed_version == failed_version
        assert len(earlier.workspaces) == len(markers)

    def test_an_unreadable_marker_is_logged(self, installer, leave_marker, caplog):
        leave_marker("not a version")
        assert installer.earlier_updates().failed_version is None
        assert "could not be read" in caplog.text

    def test_a_failure_is_reported_once_even_if_setup_still_holds_its_file(
        self, installer, leave_marker, monkeypatch
    ):
        workspace = leave_marker("0.1.14\n").parent

        def refuse(folder: Path) -> None:
            raise PermissionError(f"{folder} is in use")

        monkeypatch.setattr(shutil, "rmtree", refuse)
        with pytest.raises(PermissionError):
            installer.discard_workspace(workspace)
        assert installer.earlier_updates() == EarlierUpdates((workspace,), failed_version=None)


def test_setup_runs_without_questions_and_reopens_the_app():
    command = setup_command(Path("setup.exe"), log=Path("a b.log"), relaunch=Path("the app.exe"))
    assert command == [
        "setup.exe",
        "/SILENT",
        "/NOCANCEL",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/NOCLOSEAPPLICATIONS",
        "/LOG=a b.log",
        "/RELAUNCH=the app.exe",
    ]


def test_environment_keeps_the_users_settings_and_drops_the_app(app_folder, tmp_path):
    inside, outside = str(app_folder / "_internal-0.1.13"), str(tmp_path / "tools")
    environment = {
        "_PYI_ARCHIVE_FILE": "anything",
        "SSL_CERT_FILE": str(app_folder / "cacert.pem"),
        "HTTPS_PROXY": "http://proxy.example:8080",
        "EMPTY": "",
        "Path": os.pathsep.join([inside, outside]),
    }
    assert environment_without_app(environment, app_folder) == {
        "HTTPS_PROXY": "http://proxy.example:8080",
        "EMPTY": "",
        "Path": outside,
        "PYINSTALLER_RESET_ENVIRONMENT": "1",
    }
