"""Install console updates on macOS: stage the new ``.app`` beside the installed one.

Everything that is slow or can fail happens in ``prepare``, while the console still runs. After
the server has stopped, the process host exchanges the two apps in one step and exits. A small
process that waits for that exit then opens whichever app is at the installed path.
"""

from __future__ import annotations

import ctypes
import os
import plistlib
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers.expat import ExpatError

from api.console_installer import ConsoleInstallError, EarlierUpdates
from api.console_release import SemVer
from api.github_releases import release_page_url
from api.models.console_update import ConsoleUpdateFailureReason

from server.package_identity import CFBUNDLE_IDENTIFIER, CONSOLE_PACKAGE_DISPLAY_NAME
from server.process_host.support import HostFailure, StopThen

_WORKSPACE_PREFIX = ".planets-console-update-"
_MOUNT_NAME = "mount"
# The app's name in the published disk image. The installed copy may have another.
_APP_NAME = f"{CONSOLE_PACKAGE_DISPLAY_NAME}.app"

_HDIUTIL = "/usr/bin/hdiutil"
_DITTO = "/usr/bin/ditto"
_CODESIGN = "/usr/bin/codesign"
_OPEN = "/usr/bin/open"
# ``renamex_np`` flag from <sys/stdio.h>.
_RENAME_SWAP = 0x00000002
# ``open`` passes its environment to the app, so only what a login session gives is kept.
_RELAUNCH_ENVIRONMENT_NAMES = ("HOME", "USER", "LOGNAME", "TMPDIR")

type FolderExchange = Callable[[Path, Path], None]
type CommandRunner = Callable[[list[str]], None]


class CommandError(RuntimeError):
    """A macOS command did not succeed."""


def run_command(command: list[str]) -> None:
    completed = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        raise CommandError(
            f"{command[0]} exited with {completed.returncode}: {completed.stdout.strip()}"
        )


def load_folder_exchange() -> FolderExchange:
    """Return a function that exchanges two folders on one volume in a single step.

    The C function is found here, so that the call itself loads nothing: once the running app's
    files are exchanged, a module can no longer be imported from them.
    """
    renamex_np = ctypes.CDLL(None, use_errno=True).renamex_np
    renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    renamex_np.restype = ctypes.c_int

    def exchange_folders(first: Path, second: Path) -> None:
        if renamex_np(os.fsencode(first), os.fsencode(second), _RENAME_SWAP) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(first), None, str(second))

    return exchange_folders


class MacosConsoleInstaller:
    """The ``ConsoleInstaller`` for the ``.app`` that this process runs from.

    A workspace is a hidden folder beside the installed app, and so on the same volume. It holds
    the disk image, its mount point and the staged app; after the exchange, the old app.
    """

    def __init__(
        self,
        installed_app: Path,
        installed_version: SemVer,
        stop_then: StopThen,
        exchange_folders: FolderExchange,
        support_log: Path,
        run_command: CommandRunner = run_command,
    ) -> None:
        self._installed_app = installed_app
        self._installed_version = installed_version
        self._stop_then = stop_then
        self._exchange_folders = exchange_folders
        self._support_log = support_log
        self._run_command = run_command

    def open_workspace(self) -> Path:
        app = self._installed_app
        _require_app(app, self._installed_version, ConsoleUpdateFailureReason.NOT_IN_APPLICATIONS)
        if app.suffix != ".app" or os.statvfs(app).f_flag & os.ST_RDONLY:
            raise ConsoleInstallError(
                ConsoleUpdateFailureReason.NOT_IN_APPLICATIONS, f"{app} is not an installed app"
            )
        # Moving a folder to another parent needs write access to the folder itself.
        if not os.access(app, os.W_OK):
            raise ConsoleInstallError(
                ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE, f"{app} is not writable"
            )
        # Room for the disk image and for the staged app.
        _require_free_space(app.parent, 2 * _folder_size(app))
        try:
            workspace = Path(tempfile.mkdtemp(prefix=_WORKSPACE_PREFIX, dir=app.parent))
        except PermissionError as exc:
            raise ConsoleInstallError(
                ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE, str(exc)
            ) from exc
        try:
            self._try_exchange(workspace)
        except OSError as exc:
            shutil.rmtree(workspace)
            raise ConsoleInstallError(
                ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE,
                f"folders in {app.parent} cannot be exchanged: {exc}",
            ) from exc
        return workspace

    def prepare(
        self, installer_file: Path, version: SemVer, workspace: Path
    ) -> PreparedMacosUpdate:
        staged_app = workspace / _APP_NAME
        with self._mounted(installer_file, workspace / _MOUNT_NAME) as mount:
            published_app = mount / _APP_NAME
            if not published_app.is_dir():
                raise ConsoleInstallError(
                    ConsoleUpdateFailureReason.INSTALLER_INVALID,
                    f"{installer_file.name} does not hold {_APP_NAME}",
                )
            _require_free_space(workspace, _folder_size(published_app))
            self._run_command([_DITTO, str(published_app), str(staged_app)])
        self._run_check([_CODESIGN, "--verify", "--deep", "--strict", str(staged_app)])
        _require_app(staged_app, version, ConsoleUpdateFailureReason.INSTALLER_INVALID)
        return PreparedMacosUpdate(
            version=version,
            installed_app=self._installed_app,
            installed_version=self._installed_version,
            staged_app=staged_app,
            stop_then=self._stop_then,
            exchange_folders=self._exchange_folders,
            support_log=self._support_log,
        )

    def earlier_updates(self) -> EarlierUpdates:
        # Every account on this Mac may have workspaces in the shared Applications folder.
        # No failed version: here the host itself puts the app in place, and reports a failure.
        return EarlierUpdates(
            tuple(
                workspace
                for workspace in self._installed_app.parent.glob(f"{_WORKSPACE_PREFIX}*")
                if workspace.lstat().st_uid == os.getuid()
            )
        )

    def discard_workspace(self, workspace: Path) -> None:
        mount = workspace / _MOUNT_NAME
        if mount.is_mount():
            self._unmount(mount)
        shutil.rmtree(workspace)

    def _try_exchange(self, workspace: Path) -> None:
        first, second = workspace / "first", workspace / "second"
        first.mkdir()
        second.mkdir()
        self._exchange_folders(first, second)
        first.rmdir()
        second.rmdir()

    @contextmanager
    def _mounted(self, disk_image: Path, mount: Path) -> Iterator[Path]:
        mount.mkdir()
        self._run_check(
            [
                _HDIUTIL,
                "attach",
                "-nobrowse",
                "-readonly",
                "-noautoopen",
                "-mountpoint",
                str(mount),
                str(disk_image),
            ]
        )
        try:
            yield mount
        finally:
            self._unmount(mount)

    def _unmount(self, mount: Path) -> None:
        # Forced, as a scanner may still have a file open. A read-only image has nothing to lose.
        self._run_command([_HDIUTIL, "detach", "-force", str(mount)])

    def _run_check(self, command: list[str]) -> None:
        """Run a command that fails when the published file is not a sound one."""
        try:
            self._run_command(command)
        except CommandError as exc:
            raise ConsoleInstallError(
                ConsoleUpdateFailureReason.INSTALLER_INVALID, str(exc)
            ) from exc


@dataclass
class PreparedMacosUpdate:
    """A staged app that is checked, and the restart that puts it in place."""

    version: SemVer
    installed_app: Path
    installed_version: SemVer
    staged_app: Path
    stop_then: StopThen
    exchange_folders: FolderExchange
    support_log: Path
    _relauncher: subprocess.Popen[bytes] | None = field(default=None, init=False)
    """Kept because its pipe must stay open until this process exits."""

    def restart(self) -> None:
        # The user can move or replace the app while the update waits for this.
        _require_app(
            self.installed_app, self.installed_version, ConsoleUpdateFailureReason.RESTART_FAILED
        )
        relauncher = _start_relauncher(self.installed_app, self.support_log)
        try:
            self.stop_then(self._exchange)
        except BaseException:
            _cancel_relauncher(relauncher)
            raise
        self._relauncher = relauncher

    def _exchange(self) -> None:
        """Put the new app in place. Runs after the server has stopped."""
        try:
            self.exchange_folders(self.installed_app, self.staged_app)
        except OSError as exc:
            raise HostFailure(
                f"{CONSOLE_PACKAGE_DISPLAY_NAME} {self.version} could not be installed. "
                "Your current version is unchanged, and opens again when you close this "
                f"message.\n\n{exc.strerror}\n\n"
                f"If macOS blocked the change, allow {CONSOLE_PACKAGE_DISPLAY_NAME} in System "
                "Settings > Privacy & Security > App Management, then update again. You can "
                f"also download the new version from {release_page_url(self.version)}"
            ) from exc


def _require_app(app: Path, version: SemVer, reason: ConsoleUpdateFailureReason) -> None:
    """Raise ``ConsoleInstallError`` for ``reason`` unless ``app`` is ``version`` of this app."""
    try:
        info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    except (OSError, ValueError, ExpatError) as exc:
        raise ConsoleInstallError(reason, f"{app} has no readable Info.plist: {exc}") from exc
    if not isinstance(info, dict):
        raise ConsoleInstallError(reason, f"The Info.plist of {app} holds no keys")
    found = (info.get("CFBundleIdentifier"), info.get("CFBundleShortVersionString"))
    if found != (CFBUNDLE_IDENTIFIER, str(version)):
        raise ConsoleInstallError(
            reason, f"expected {CFBUNDLE_IDENTIFIER} {version} at {app}, found {found}"
        )


def _start_relauncher(app: Path, support_log: Path) -> subprocess.Popen[bytes]:
    """Start a process that opens ``app`` once this process has exited, however that happens.

    It waits for the end of its standard input, a pipe that only this process holds open.
    Its errors go to ``support_log``, as this process is gone when it opens the app.
    """
    environment = {
        name: os.environ[name] for name in _RELAUNCH_ENVIRONMENT_NAMES if name in os.environ
    }
    environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    with support_log.open("ab") as log:
        return subprocess.Popen(
            ["/bin/sh", "-c", 'cat >/dev/null; exec "$1" -n "$2"', "sh", _OPEN, str(app)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=log,
            env=environment,
            start_new_session=True,
        )


def _cancel_relauncher(relauncher: subprocess.Popen[bytes]) -> None:
    """End the waiting process before its pipe closes, so that it opens nothing."""
    relauncher.kill()
    relauncher.wait()
    relauncher.stdin.close()


def _folder_size(folder: Path) -> int:
    return sum(
        (parent / name).lstat().st_size for parent, _, names in folder.walk() for name in names
    )


def _require_free_space(folder: Path, size: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < size:
        raise ConsoleInstallError(
            ConsoleUpdateFailureReason.DISK_FULL,
            f"{folder} has {free} bytes free, and the update needs {size}",
        )
