"""What the console updater needs from the code that installs a console package on one platform.

The updater downloads and checks the installer file, and owns the update state. An installer
owns everything specific to the platform: whether this copy of the console can be replaced, the
workspace folders, making the new version ready, and putting it in place after a restart.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from api.console_release import SemVer
from api.exceptions import CoreAPIError
from api.models.console_update import ConsoleUpdateFailureReason


class ConsoleInstallError(CoreAPIError):
    """An update cannot go on. Users see text for ``reason``; the message is for the log."""

    def __init__(self, reason: ConsoleUpdateFailureReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class EarlierUpdates:
    """What updates of earlier processes left behind."""

    workspaces: tuple[Path, ...] = ()
    """Every workspace on disk that this user owns, whichever process opened it."""
    failed_version: SemVer | None = None
    """A version that was handed to a setup program but is not what now runs."""


class PreparedConsoleUpdate(Protocol):
    """A new version that is checked and ready to be put in place."""

    def restart(self) -> None:
        """Begin the restart into the new version, and return without waiting for it.

        The new version is put in place only after the server has stopped. Returning means that
        the restart is certain to go on. If it cannot begin, this raises, having undone
        whatever it started, so that a later quit installs nothing.

        Called at most once. After it returns, the updater keeps this object until the process
        exits, so it may own what the restart depends on, such as an open pipe.
        """
        ...


class ConsoleInstaller(Protocol):
    """Installs console packages on one platform.

    Except where stated, methods run on an update's own thread and may be slow. A cancelled
    update can still be in one of them while the next update runs, so calls for different
    workspaces must not affect each other.
    """

    def open_workspace(self) -> Path:
        """Create a new folder to hold one update's files, and return it.

        Called before anything is downloaded, so this is where an installed copy that cannot be
        replaced is refused. Raises ``ConsoleInstallError``, leaving no folder behind.
        """
        ...

    def prepare(
        self, installer_file: Path, version: SemVer, workspace: Path
    ) -> PreparedConsoleUpdate:
        """Make ``version`` ready to put in place, using ``workspace``.

        ``installer_file`` is in ``workspace``, and is the published file for ``version``. Every
        check that can be made while the app runs is made here. The installed copy is not
        changed. Raises ``ConsoleInstallError`` on failure; the caller then discards the
        workspace, so nothing in it may still be in use.
        """
        ...

    def earlier_updates(self) -> EarlierUpdates:
        """What earlier updates left on disk, and whether one did not take effect.

        Meant for the start of the process, before an update can open a workspace that is in use.
        """
        ...

    def discard_workspace(self, workspace: Path) -> None:
        """Delete ``workspace`` and everything in it.

        Also called on a request thread, when a restart cannot begin. Raises when something
        cannot be deleted; it then stays a leftover.
        """
        ...
