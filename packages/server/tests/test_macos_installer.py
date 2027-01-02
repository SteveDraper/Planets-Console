"""Updating the installed ``.app``: each macOS command replaced, on real folders."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from api.console_installer import ConsoleInstallError
from api.console_release import SemVer
from api.github_releases import release_page_url
from api.models.console_update import ConsoleUpdateFailureReason
from api.services.console_update_service import get_console_updater
from api_test_support.console_installer_contract import ConsoleInstallerContract
from server.package_identity import CFBUNDLE_IDENTIFIER
from server.process_host import disk_space, macos_installer, runtime
from server.process_host.macos_installer import (
    CommandError,
    MacosConsoleInstaller,
    load_folder_exchange,
    run_command,
)
from server.process_host.support import HostFailure

from tests.process_host_helpers import freeze_process_host, stub_primary_server, swap_folders

_APP_NAME = "Planets Console.app"
_INSTALLED_VERSION = SemVer(0, 1, 11)
_NEW_VERSION = SemVer(0, 1, 12)
_APP_CONTENT_SIZE = 1000


def _write_app(app: Path, version: str, identifier: str = CFBUNDLE_IDENTIFIER) -> None:
    contents = app / "Contents"
    contents.mkdir(parents=True)
    info = {"CFBundleIdentifier": identifier, "CFBundleShortVersionString": version}
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    (contents / "program").write_bytes(b"x" * _APP_CONTENT_SIZE)


def _app_version(app: Path) -> str:
    return plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleShortVersionString"]


@dataclass
class _FakeMacCommands:
    """Stands in for ``hdiutil``, ``ditto`` and ``codesign``, over one published disk image."""

    image_app_name: str = _APP_NAME
    image_version: str = str(_NEW_VERSION)
    image_identifier: str = CFBUNDLE_IDENTIFIER
    failing: str | None = None
    """The start of the command that fails, without its folder."""
    commands: list[list[str]] = field(default_factory=list)

    def __call__(self, command: list[str]) -> None:
        self.commands.append(command)
        if self.failing is not None and self.names[-1].startswith(self.failing):
            raise CommandError(f"{self.failing} failed")
        match command:
            case ["/usr/bin/hdiutil", "attach", *_, "-mountpoint", mount, _image]:
                app = Path(mount) / self.image_app_name
                _write_app(app, self.image_version, self.image_identifier)
            case ["/usr/bin/hdiutil", "detach", *_, mount]:
                for mounted in Path(mount).iterdir():
                    shutil.rmtree(mounted)
            case ["/usr/bin/ditto", source, destination]:
                shutil.copytree(source, destination)
            case ["/usr/bin/codesign", *_]:
                pass
            case _:
                raise AssertionError(f"unexpected command {command}")

    @property
    def names(self) -> list[str]:
        return [" ".join(command).removeprefix("/usr/bin/") for command in self.commands]


@pytest.fixture
def installed_app(tmp_path):
    app = tmp_path / "Applications" / _APP_NAME
    _write_app(app, str(_INSTALLED_VERSION))
    return app


def _replace_app(app: Path, version: str, identifier: str = CFBUNDLE_IDENTIFIER) -> None:
    shutil.rmtree(app)
    _write_app(app, version, identifier)


@pytest.fixture(
    params=[
        pytest.param(shutil.rmtree, id="missing"),
        pytest.param(lambda app: app.rename(app.with_name("Renamed.app")), id="renamed"),
        pytest.param(lambda app: _replace_app(app, "0.1.13"), id="another version"),
        pytest.param(
            lambda app: _replace_app(app, str(_INSTALLED_VERSION), "com.example.other"),
            id="another identifier",
        ),
        pytest.param(lambda app: (app / "Contents/Info.plist").unlink(), id="no Info.plist"),
        pytest.param(
            lambda app: (app / "Contents/Info.plist").write_bytes(b"<plist><dict>"),
            id="malformed Info.plist",
        ),
        pytest.param(
            lambda app: (app / "Contents/Info.plist").write_bytes(plistlib.dumps([])),
            id="Info.plist without keys",
        ),
    ]
)
def change_installed_app(request) -> Callable[[Path], object]:
    """A change after which the installed path no longer holds the app that is running."""
    return request.param


@pytest.fixture
def commands():
    return _FakeMacCommands()


@pytest.fixture
def support_log(tmp_path):
    log = tmp_path / "process-host.log"
    log.write_text("earlier line\n")
    return log


@pytest.fixture
def after_stop_actions():
    """What the installer asked the host to run after the stop."""
    return []


@pytest.fixture
def installer(installed_app, commands, after_stop_actions, support_log):
    return MacosConsoleInstaller(
        installed_app=installed_app,
        installed_version=_INSTALLED_VERSION,
        stop_then=after_stop_actions.append,
        exchange_folders=swap_folders,
        support_log=support_log,
        run_command=commands,
    )


@pytest.fixture
def unwritable_app(installed_app):
    installed_app.chmod(0o555)
    yield installed_app
    installed_app.chmod(0o755)


class TestMacosConsoleInstallerContract(ConsoleInstallerContract):
    @pytest.fixture
    def installer(self, installer):
        return installer

    @pytest.fixture
    def refusing_installer(self, installer, unwritable_app):
        return installer


class TestOpenWorkspace:
    def _refusal(self, installer: MacosConsoleInstaller) -> ConsoleUpdateFailureReason:
        with pytest.raises(ConsoleInstallError) as caught:
            installer.open_workspace()
        assert installer.earlier_updates().workspaces == ()
        return caught.value.reason

    def test_is_a_hidden_empty_folder_beside_the_installed_app(self, installer, installed_app):
        workspace = installer.open_workspace()

        assert workspace.parent == installed_app.parent
        assert workspace.name.startswith(".planets-console-update-")
        assert list(workspace.iterdir()) == []

    def test_refuses_a_read_only_volume(self, installer, monkeypatch):
        monkeypatch.setattr(
            macos_installer.os, "statvfs", lambda path: SimpleNamespace(f_flag=os.ST_RDONLY)
        )
        assert self._refusal(installer) is ConsoleUpdateFailureReason.NOT_IN_APPLICATIONS

    def test_refuses_an_installed_path_that_does_not_hold_this_app(
        self, installer, installed_app, change_installed_app
    ):
        change_installed_app(installed_app)
        assert self._refusal(installer) is ConsoleUpdateFailureReason.NOT_IN_APPLICATIONS

    def test_refuses_a_folder_that_is_not_named_as_an_app(self, commands, tmp_path, support_log):
        folder = tmp_path / "Planets Console"
        _write_app(folder, str(_INSTALLED_VERSION))
        installer = MacosConsoleInstaller(
            installed_app=folder,
            installed_version=_INSTALLED_VERSION,
            stop_then=lambda action: None,
            exchange_folders=swap_folders,
            support_log=support_log,
            run_command=commands,
        )
        assert self._refusal(installer) is ConsoleUpdateFailureReason.NOT_IN_APPLICATIONS

    def test_refuses_an_app_that_this_user_cannot_write(self, installer, unwritable_app):
        assert self._refusal(installer) is ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE

    def test_refuses_a_parent_folder_that_this_user_cannot_write(self, installer, installed_app):
        installed_app.parent.chmod(0o555)
        try:
            assert self._refusal(installer) is ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE
        finally:
            installed_app.parent.chmod(0o755)

    def test_refuses_a_volume_that_cannot_exchange_folders(
        self, installed_app, commands, support_log
    ):
        def refuse(first: Path, second: Path) -> None:
            raise OSError("not supported")

        installer = MacosConsoleInstaller(
            installed_app=installed_app,
            installed_version=_INSTALLED_VERSION,
            stop_then=lambda action: None,
            exchange_folders=refuse,
            support_log=support_log,
            run_command=commands,
        )
        assert self._refusal(installer) is ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE

    def test_needs_free_space_for_twice_the_installed_app(
        self, installer, installed_app, monkeypatch
    ):
        app_size = sum(path.stat().st_size for path in installed_app.rglob("*") if path.is_file())
        free = SimpleNamespace(free=2 * app_size)
        monkeypatch.setattr(disk_space.shutil, "disk_usage", lambda path: free)
        installer.discard_workspace(installer.open_workspace())

        free.free -= 1
        assert self._refusal(installer) is ConsoleUpdateFailureReason.DISK_FULL


class TestPrepare:
    @pytest.fixture
    def workspace(self, installer):
        return installer.open_workspace()

    @pytest.fixture
    def prepare(self, installer, workspace):
        return lambda: installer.prepare(workspace / "new.dmg", _NEW_VERSION, workspace)

    def _failure(self, prepare: Callable[[], object]) -> ConsoleUpdateFailureReason:
        with pytest.raises(ConsoleInstallError) as caught:
            prepare()
        return caught.value.reason

    def test_mounts_copies_unmounts_and_checks(self, prepare, workspace, commands, installed_app):
        prepare()

        mount = str(workspace / "mount")
        staged_app = str(workspace / _APP_NAME)
        assert commands.commands == [
            [
                "/usr/bin/hdiutil",
                "attach",
                "-nobrowse",
                "-readonly",
                "-noautoopen",
                "-mountpoint",
                mount,
                str(workspace / "new.dmg"),
            ],
            ["/usr/bin/ditto", f"{mount}/{_APP_NAME}", staged_app],
            ["/usr/bin/hdiutil", "detach", "-force", mount],
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", staged_app],
        ]
        assert _app_version(installed_app) == str(_INSTALLED_VERSION)

    def test_a_failed_copy_still_unmounts(self, prepare, commands):
        commands.failing = "ditto"

        with pytest.raises(CommandError):
            prepare()

        assert commands.names[-1].startswith("hdiutil detach")

    def test_an_image_that_does_not_mount_is_invalid(self, prepare, commands):
        commands.failing = "hdiutil attach"
        assert self._failure(prepare) is ConsoleUpdateFailureReason.INSTALLER_INVALID
        assert len(commands.commands) == 1

    @pytest.mark.parametrize(
        ("wrong", "value"),
        [
            ("image_app_name", "Other.app"),
            ("image_identifier", "com.example.other"),
            ("image_version", "0.1.13"),
            ("failing", "codesign"),
        ],
    )
    def test_an_image_without_the_expected_app_is_invalid(self, prepare, commands, wrong, value):
        setattr(commands, wrong, value)

        assert self._failure(prepare) is ConsoleUpdateFailureReason.INSTALLER_INVALID
        assert any(name.startswith("hdiutil detach") for name in commands.names)

    def test_needs_free_space_for_the_app_in_the_image(self, prepare, commands, monkeypatch):
        monkeypatch.setattr(
            disk_space.shutil,
            "disk_usage",
            lambda path: SimpleNamespace(free=_APP_CONTENT_SIZE),
        )

        assert self._failure(prepare) is ConsoleUpdateFailureReason.DISK_FULL
        assert [name.split()[1] for name in commands.names] == ["attach", "detach"]


class TestLeftovers:
    def test_only_those_of_this_user_count(self, installer, monkeypatch):
        workspace = installer.open_workspace()
        assert installer.earlier_updates().workspaces == (workspace,)

        monkeypatch.setattr(macos_installer.os, "getuid", lambda: workspace.stat().st_uid + 1)
        assert installer.earlier_updates().workspaces == ()

    def test_a_mounted_image_is_detached_before_the_folder_is_deleted(
        self, installer, commands, monkeypatch
    ):
        workspace = installer.open_workspace()
        mount = workspace / "mount"
        mount.mkdir()
        monkeypatch.setattr(Path, "is_mount", lambda path: path == mount)

        installer.discard_workspace(workspace)

        assert commands.commands == [["/usr/bin/hdiutil", "detach", "-force", str(mount)]]
        assert not workspace.exists()

    def test_nothing_is_deleted_while_the_image_stays_mounted(
        self, installer, commands, monkeypatch
    ):
        workspace = installer.open_workspace()
        mount = workspace / "mount"
        mount.mkdir()
        monkeypatch.setattr(Path, "is_mount", lambda path: path == mount)
        commands.failing = "hdiutil detach"

        with pytest.raises(CommandError):
            installer.discard_workspace(workspace)

        assert mount.is_dir()


class TestRestart:
    @pytest.fixture
    def opened(self, tmp_path):
        """A file that holds the arguments with which the waiting process opened something."""
        return tmp_path / "opened"

    @pytest.fixture
    def waiting_processes(self, monkeypatch, tmp_path, opened):
        """Real waiting processes, with a stand-in for ``open``."""
        monkeypatch.setenv("_MEIPASS2", "a variable of the running app")
        stand_in = tmp_path / "open"
        stand_in.write_text(
            "#!/bin/sh\n"
            f'printf "%s|" "$@" "$PYINSTALLER_RESET_ENVIRONMENT" "$_MEIPASS2" > "{opened}"\n'
        )
        stand_in.chmod(0o755)
        monkeypatch.setattr(macos_installer, "_OPEN", str(stand_in))
        processes: list[subprocess.Popen[bytes]] = []
        start = subprocess.Popen

        def record(*args, **kwargs):
            processes.append(start(*args, **kwargs))
            return processes[-1]

        monkeypatch.setattr(macos_installer.subprocess, "Popen", record)
        yield processes
        for process in processes:
            process.kill()
            process.wait()
            process.stdin.close()

    @pytest.fixture
    def prepare(self, installer):
        def prepare():
            workspace = installer.open_workspace()
            return installer.prepare(workspace / "new.dmg", _NEW_VERSION, workspace)

        return prepare

    def test_exchanges_after_the_stop_and_opens_after_the_exit(
        self, prepare, installer, installed_app, after_stop_actions, waiting_processes, opened
    ):
        prepared = prepare()
        prepared.restart()

        [waiting] = waiting_processes
        [exchange] = after_stop_actions
        assert _app_version(installed_app) == str(_INSTALLED_VERSION)
        exchange()
        assert _app_version(installed_app) == str(_NEW_VERSION)
        [workspace] = installer.earlier_updates().workspaces
        assert _app_version(workspace / _APP_NAME) == str(_INSTALLED_VERSION)
        assert waiting.poll() is None
        assert not opened.exists()

        # What the end of the host process does.
        waiting.stdin.close()
        assert waiting.wait(timeout=10) == 0
        assert opened.read_text() == f"-n|{installed_app}|1||"

    def test_does_not_begin_when_the_installed_path_no_longer_holds_this_app(
        self,
        prepare,
        installed_app,
        change_installed_app,
        after_stop_actions,
        waiting_processes,
    ):
        prepared = prepare()
        change_installed_app(installed_app)
        folder = installed_app.parent
        files_before = {path: path.stat().st_ino for path in folder.rglob("*")}

        with pytest.raises(ConsoleInstallError) as caught:
            prepared.restart()

        assert caught.value.reason is ConsoleUpdateFailureReason.RESTART_FAILED
        assert waiting_processes == []
        assert after_stop_actions == []
        assert {path: path.stat().st_ino for path in folder.rglob("*")} == files_before

    def test_a_refused_stop_opens_nothing(
        self, installed_app, commands, waiting_processes, opened, support_log
    ):
        def refuse(action: Callable[[], None]) -> None:
            raise RuntimeError("already stopping")

        installer = MacosConsoleInstaller(
            installed_app=installed_app,
            installed_version=_INSTALLED_VERSION,
            stop_then=refuse,
            exchange_folders=swap_folders,
            support_log=support_log,
            run_command=commands,
        )
        workspace = installer.open_workspace()
        prepared = installer.prepare(workspace / "new.dmg", _NEW_VERSION, workspace)

        with pytest.raises(RuntimeError, match="already stopping"):
            prepared.restart()

        [waiting] = waiting_processes
        assert waiting.returncode is not None
        assert waiting.stdin.closed
        assert not opened.exists()
        assert _app_version(installed_app) == str(_INSTALLED_VERSION)

    def test_a_failure_to_open_the_app_reaches_the_support_log(
        self, prepare, waiting_processes, support_log, tmp_path
    ):
        (tmp_path / "open").write_text("#!/bin/sh\necho no such app >&2; echo noise; exit 1\n")
        prepare().restart()

        [waiting] = waiting_processes
        waiting.stdin.close()

        assert waiting.wait(timeout=10) == 1
        assert support_log.read_text() == "earlier line\nno such app\n"

    def test_a_support_log_that_cannot_be_opened_fails_the_restart(
        self, prepare, after_stop_actions, waiting_processes, support_log
    ):
        prepared = prepare()
        support_log.unlink()
        support_log.mkdir()

        with pytest.raises(IsADirectoryError):
            prepared.restart()

        assert waiting_processes == []
        assert after_stop_actions == []

    def test_a_failed_exchange_names_the_permission_and_the_download(
        self, prepare, installed_app, after_stop_actions, waiting_processes
    ):
        prepare().restart()
        [exchange] = after_stop_actions
        installed_app.rename(installed_app.with_name("moved.app"))

        with pytest.raises(HostFailure) as caught:
            exchange()

        assert "App Management" in str(caught.value)
        assert release_page_url(_NEW_VERSION) in str(caught.value)

    def test_the_process_host_updates_the_app_it_runs_from(
        self,
        installed_app,
        commands,
        support_log,
        waiting_processes,
        tmp_path,
        monkeypatch,
        stub_hard_exit,
        empty_updater_slot,
    ):
        (tmp_path / "open").write_text('#!/bin/sh\necho "opened $2" >&2\n')
        stub_primary_server(
            monkeypatch, tmp_path, wait_for_health=lambda port: None, open_spa=lambda port: None
        )
        freeze_process_host(
            monkeypatch,
            tmp_path,
            os_platform="darwin",
            program=installed_app / "Contents" / "MacOS" / "Planets Console",
            version=_INSTALLED_VERSION,
        )
        monkeypatch.setattr(
            macos_installer,
            "MacosConsoleInstaller",
            partial(MacosConsoleInstaller, run_command=commands),
        )
        monkeypatch.setattr(runtime, "show_failure_dialog", pytest.fail)
        monkeypatch.setattr(runtime, "_request_native_quit", lambda: None)

        def update_then_quit(session: runtime.ProcessHostSession) -> None:
            installer = get_console_updater()._installer
            workspace = installer.open_workspace()
            assert workspace.parent == installed_app.parent
            installer.prepare(workspace / "new.dmg", _NEW_VERSION, workspace).restart()
            assert session.after_stop is not None
            assert _app_version(installed_app) == str(_INSTALLED_VERSION)

        monkeypatch.setattr(runtime, "_run_native_loop", update_then_quit)

        runtime._run_as_primary(MagicMock(), support_log)

        assert _app_version(installed_app) == str(_NEW_VERSION)
        [waiting] = waiting_processes
        waiting.stdin.close()
        assert waiting.wait(timeout=10) == 0
        assert support_log.read_text() == f"earlier line\nopened {installed_app}\n"


def test_a_failed_command_reports_what_it_printed():
    with pytest.raises(CommandError, match="(?s)/bin/sh.*3.*no such image"):
        run_command(["/bin/sh", "-c", "echo no such image >&2; exit 3"])


@pytest.mark.skipif(sys.platform != "darwin", reason="renamex_np is a macOS call")
class TestFolderExchange:
    def test_exchanges_two_folders(self, tmp_path):
        installed, staged = tmp_path / "installed", tmp_path / "workspace" / "staged"
        installed.mkdir()
        staged.mkdir(parents=True)
        (installed / "old").touch()
        (staged / "new").touch()

        load_folder_exchange()(installed, staged)

        assert [path.name for path in installed.iterdir()] == ["new"]
        assert [path.name for path in staged.iterdir()] == ["old"]

    def test_a_failure_changes_nothing(self, tmp_path):
        installed = tmp_path / "installed"
        installed.mkdir()

        with pytest.raises(FileNotFoundError):
            load_folder_exchange()(installed, tmp_path / "missing")

        assert installed.is_dir()
