"""Give a packaged process host its console updater, and clean up after earlier updates."""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from api.console_installer import ConsoleInstaller, EarlierUpdates
from api.console_release import ConsolePlatform, SemVer, parse_semver
from api.services.console_update_service import install_console_updater
from api.services.console_updater import ConsoleUpdater

from server.console_data_directory import console_data_directory
from server.package_identity import console_package_version
from server.process_host.bundled_paths import is_frozen, running_macos_app
from server.process_host.support import StopThen

_LOGGER = logging.getLogger("server.process_host")

# ``sys.platform`` to the package built for it.
_CONSOLE_PLATFORMS = {
    "darwin": ConsolePlatform.MACOS_ARM64,
    "win32": ConsolePlatform.WINDOWS_X64,
}


def set_up_console_update(stop_then: StopThen, support_log: Path) -> Callable[[], None]:
    """Install this process's updater. Return the cleanup to start once the server is healthy.

    Call it before the server starts. The cleanup deletes only what is on disk now, so it
    cannot delete the workspace of an update that the server starts later. A run from source
    gets no updater and has nothing to clean up.
    """
    if not is_frozen():
        return _no_cleanup
    version = parse_semver(console_package_version())
    installer = _console_installer(stop_then, version, support_log)
    earlier_updates = EarlierUpdates() if installer is None else _earlier_updates(installer)
    install_console_updater(
        ConsoleUpdater(
            version=version,
            platform=_CONSOLE_PLATFORMS[sys.platform],
            installer=installer,
            failed_version=earlier_updates.failed_version,
        )
    )
    if installer is None or not earlier_updates.workspaces:
        return _no_cleanup

    def start_cleanup() -> None:
        threading.Thread(
            target=_discard_workspaces,
            args=(installer, earlier_updates.workspaces),
            name="console-update-cleanup",
            daemon=True,
        ).start()

    return start_cleanup


def _no_cleanup() -> None:
    return None


def _console_installer(
    stop_then: StopThen, version: SemVer, support_log: Path
) -> ConsoleInstaller | None:
    """The installer for this platform's package, or None when updates cannot be installed."""
    if sys.platform == "win32":
        from server.process_host.windows_installer import SETUP_LOG_NAME, WindowsConsoleInstaller

        return WindowsConsoleInstaller(
            installed_exe=Path(sys.executable),
            installed_version=version,
            data_directory=console_data_directory(),
            setup_log=support_log.with_name(SETUP_LOG_NAME),
            stop_then=stop_then,
        )
    if sys.platform != "darwin":
        return None
    from server.process_host.macos_installer import MacosConsoleInstaller, load_folder_exchange

    return MacosConsoleInstaller(
        installed_app=running_macos_app(),
        installed_version=version,
        stop_then=stop_then,
        exchange_folders=load_folder_exchange(),
        support_log=support_log,
    )


def _earlier_updates(installer: ConsoleInstaller) -> EarlierUpdates:
    """What earlier updates left behind. An error here never stops a launch."""
    try:
        return installer.earlier_updates()
    except Exception:
        _LOGGER.exception("Files of earlier updates could not be listed")
        return EarlierUpdates()


def _discard_workspaces(installer: ConsoleInstaller, workspaces: tuple[Path, ...]) -> None:
    for workspace in workspaces:
        try:
            installer.discard_workspace(workspace)
        except Exception:
            _LOGGER.exception("Files of an earlier update could not be removed: %s", workspace)
