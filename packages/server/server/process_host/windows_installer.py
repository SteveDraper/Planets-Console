"""Install console updates on Windows: start the published setup program once the server stops.

Setup copies the new version beside the installed one, waits for this process to exit, replaces
the exe and opens the app again, whether or not the install worked (``console_package.iss``).
This process is gone by then. So before it starts setup it leaves a marker with the new version
in the update's workspace, and the next launch compares that with its own version.
"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from api.console_installer import ConsoleInstallError, EarlierUpdates
from api.console_release import SemVer, parse_semver
from api.github_releases import release_page_url
from api.models.console_update import ConsoleUpdateFailureReason

from server.package_identity import CONSOLE_PACKAGE_DISPLAY_NAME, INNO_APP_ID
from server.process_host.disk_space import folder_size, require_free_space
from server.process_host.support import HostFailure, StopThen

SETUP_LOG_NAME = "setup.log"
_UPDATES_FOLDER_NAME = "updates"
_WORKSPACE_PREFIX = "update-"
_MARKER_NAME = "setup-started"
# Where Inno Setup records the folder that it installed to.
_INNO_APP_FOLDER_VALUE = "Inno Setup: App Path"

_LOGGER = logging.getLogger("server.process_host")

type ProcessStarter = Callable[[list[str], Mapping[str, str], Path], object]


def uninstall_key(app_id: str) -> str:
    """The key under ``HKEY_CURRENT_USER`` where setup registers the app."""
    return rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{app_id}_is1"


def read_installed_folder(app_id: str = INNO_APP_ID) -> Path | None:
    """The folder that setup installed the app to for this user, or None."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, uninstall_key(app_id)) as key:
            folder, _ = winreg.QueryValueEx(key, _INNO_APP_FOLDER_VALUE)
    except FileNotFoundError:
        return None
    return Path(folder)


def setup_command(setup: Path, *, log: Path, relaunch: Path) -> list[str]:
    """Run ``setup`` with only its progress window, and have it open ``relaunch`` at the end."""
    return [
        str(setup),
        "/SILENT",
        "/NOCANCEL",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/NOCLOSEAPPLICATIONS",
        f"/LOG={log}",
        f"/RELAUNCH={relaunch}",
    ]


def environment_without_app(environment: Mapping[str, str], app_folder: Path) -> dict[str, str]:
    """Drop what ties a process to this PyInstaller app, and keep the user's own settings."""

    def is_inside_app(value: str) -> bool:
        return bool(value) and Path(value).is_relative_to(app_folder)

    kept = {}
    for name, value in environment.items():
        if name.upper() == "PATH":
            entries = value.split(os.pathsep)
            kept[name] = os.pathsep.join(each for each in entries if not is_inside_app(each))
        elif not name.startswith("_PYI_") and not is_inside_app(value):
            kept[name] = value
    return kept | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}


def clear_dll_directory() -> None:
    """Undo the DLL folder that PyInstaller sets, which started processes would inherit."""
    ctypes.windll.kernel32.SetDllDirectoryW(None)


def start_process(
    command: list[str], environment: Mapping[str, str], working_directory: Path
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(command, cwd=working_directory, env=environment)


class WindowsConsoleInstaller:
    """The ``ConsoleInstaller`` for the copy that the setup program installed for this user.

    A workspace is a folder in the console data directory. It holds the setup program and, once
    that has been started, the marker.
    """

    def __init__(
        self,
        installed_exe: Path,
        installed_version: SemVer,
        data_directory: Path,
        setup_log: Path,
        stop_then: StopThen,
        read_installed_folder: Callable[[], Path | None] = read_installed_folder,
        clear_dll_directory: Callable[[], None] = clear_dll_directory,
        start_process: ProcessStarter = start_process,
    ) -> None:
        self._installed_exe = installed_exe
        self._installed_version = installed_version
        self._data_directory = data_directory
        self._updates_folder = data_directory / _UPDATES_FOLDER_NAME
        self._setup_log = setup_log
        self._stop_then = stop_then
        self._read_installed_folder = read_installed_folder
        self._clear_dll_directory = clear_dll_directory
        self._start_process = start_process

    def open_workspace(self) -> Path:
        app_folder = self._installed_exe.parent
        installed_folder = self._read_installed_folder()
        if installed_folder is None or not _is_same_folder(app_folder, installed_folder):
            raise ConsoleInstallError(
                ConsoleUpdateFailureReason.NOT_INSTALLED,
                f"running from {app_folder}, and setup installed to {installed_folder}",
            )
        # Room for the download and for the new version beside the installed one.
        require_free_space(app_folder, 2 * folder_size(app_folder))
        self._updates_folder.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=_WORKSPACE_PREFIX, dir=self._updates_folder))

    def prepare(
        self, installer_file: Path, version: SemVer, workspace: Path
    ) -> PreparedWindowsUpdate:
        # Nothing to unpack: setup does that after the restart has begun.
        return PreparedWindowsUpdate(
            version=version,
            setup=installer_file,
            marker=workspace / _MARKER_NAME,
            installed_exe=self._installed_exe,
            data_directory=self._data_directory,
            setup_log=self._setup_log,
            stop_then=self._stop_then,
            clear_dll_directory=self._clear_dll_directory,
            start_process=self._start_process,
        )

    def earlier_updates(self) -> EarlierUpdates:
        workspaces = tuple(self._updates_folder.glob(f"{_WORKSPACE_PREFIX}*"))
        started = [version for each in workspaces if (version := _read_marker(each)) is not None]
        # An equal version means that setup worked. A lower one was overtaken by hand.
        failed = [version for version in started if version > self._installed_version]
        return EarlierUpdates(workspaces, failed_version=max(failed, default=None))

    def discard_workspace(self, workspace: Path) -> None:
        # First, so that a failure is not reported again if setup still holds its own file.
        (workspace / _MARKER_NAME).unlink(missing_ok=True)
        shutil.rmtree(workspace)


@dataclass(frozen=True)
class PreparedWindowsUpdate:
    """A downloaded setup program, and the restart that runs it."""

    version: SemVer
    setup: Path
    marker: Path
    installed_exe: Path
    data_directory: Path
    setup_log: Path
    stop_then: StopThen
    clear_dll_directory: Callable[[], None]
    start_process: ProcessStarter

    def restart(self) -> None:
        # A virus scanner can remove the file while the update waits for this.
        if not self.setup.is_file():
            raise ConsoleInstallError(
                ConsoleUpdateFailureReason.RESTART_FAILED, f"{self.setup} is gone"
            )
        self.stop_then(self._start_setup)

    def _start_setup(self) -> None:
        """Hand the update to setup. Runs after the server has stopped."""
        try:
            # Setup ends at once, without opening the app again, if it cannot open its log.
            self.setup_log.unlink(missing_ok=True)
        except OSError as exc:
            raise self._failure(
                "Another setup may still be running. Let it finish before you update again.", exc
            ) from exc
        try:
            self.marker.write_text(f"{self.version}\n", encoding="utf-8")
            self.clear_dll_directory()
            self.start_process(
                setup_command(self.setup, log=self.setup_log, relaunch=self.installed_exe),
                environment_without_app(os.environ, self.installed_exe.parent),
                # Not the workspace, which could not be deleted while setup runs in it.
                self.data_directory,
            )
        except OSError as exc:
            raise self._failure(
                "You can also download the new version from "
                f"{release_page_url(self.version)} and install it yourself.",
                exc,
            ) from exc

    def _failure(self, advice: str, cause: OSError) -> HostFailure:
        return HostFailure(
            f"{CONSOLE_PACKAGE_DISPLAY_NAME} {self.version} could not be installed. Your current "
            "version is unchanged. Close this message, then open "
            f"{CONSOLE_PACKAGE_DISPLAY_NAME} again from the Start Menu.\n\n{cause}\n\n{advice}"
        )


def _is_same_folder(first: Path, second: Path) -> bool:
    try:
        return first.samefile(second)
    except OSError:
        return False


def _read_marker(workspace: Path) -> SemVer | None:
    """The version that was handed to setup from ``workspace``, or None."""
    try:
        return parse_semver((workspace / _MARKER_NAME).read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        return None
    except OSError, ValueError:
        _LOGGER.exception("The marker of an earlier update could not be read: %s", workspace)
        return None
