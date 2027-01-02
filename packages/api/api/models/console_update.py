"""Outcomes of a check for a newer console package, and the states of installing one."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from api.console_release import SemVer


@dataclass(frozen=True)
class ConsoleUpToDate:
    """No release is newer than the installed version."""

    installed_version: SemVer


@dataclass(frozen=True)
class _NewerConsoleRelease:
    installed_version: SemVer
    latest_version: SemVer
    published_at: datetime
    release_page_url: str


@dataclass(frozen=True)
class ConsoleUpdateAvailable(_NewerConsoleRelease):
    """A newer release has an installer for this platform."""

    download_size_bytes: int
    can_install: bool
    """Whether this process can install it, rather than only point to the download."""


@dataclass(frozen=True)
class ConsoleInstallerMissing(_NewerConsoleRelease):
    """A newer release has no installer for this platform."""


@dataclass(frozen=True)
class ConsoleUpdateRateLimited:
    """GitHub asked for a wait before the next request."""

    retry_at: datetime | None
    """When to ask again, or None when GitHub did not say."""


@dataclass(frozen=True)
class ConsoleUpdateUnavailable:
    """The latest release could not be read."""


ConsoleUpdateCheck = (
    ConsoleUpToDate
    | ConsoleUpdateAvailable
    | ConsoleInstallerMissing
    | ConsoleUpdateRateLimited
    | ConsoleUpdateUnavailable
)


class ConsoleUpdateFailureReason(StrEnum):
    """Why an update could not be installed."""

    NOT_IN_APPLICATIONS = "not_in_applications"
    """The console runs from a place where it cannot be replaced, such as a disk image."""
    NOT_INSTALLED = "not_installed"
    """This copy of the console is not the one that the setup program installed."""
    FOLDER_NOT_WRITABLE = "folder_not_writable"
    """This user may not replace the installed app."""
    DOWNLOAD_FAILED = "download_failed"
    DOWNLOAD_CORRUPT = "download_corrupt"
    """The downloaded file is not the published one."""
    DISK_FULL = "disk_full"
    INSTALLER_INVALID = "installer_invalid"
    """The published file does not hold the expected app."""
    RESTART_FAILED = "restart_failed"
    INSTALL_FAILED = "install_failed"
    """An earlier process handed the update to a setup program, which did not install it."""
    UNEXPECTED = "unexpected"


@dataclass(frozen=True)
class ConsoleUpdateIdle:
    """No update is under way."""


@dataclass(frozen=True)
class ConsoleUpdateDownloading:
    """The installer is being downloaded."""

    version: SemVer
    received_bytes: int
    total_bytes: int


@dataclass(frozen=True)
class ConsoleUpdatePreparing:
    """The downloaded installer is being checked, and unpacked where that needs no restart."""

    version: SemVer


@dataclass(frozen=True)
class ConsoleUpdateReady:
    """The new version waits for a restart to be installed."""

    version: SemVer


@dataclass(frozen=True)
class ConsoleUpdateRestarting:
    """The process is about to exit, and the new version will open. Final."""

    version: SemVer


@dataclass(frozen=True)
class ConsoleUpdateFailed:
    """The update ended without changing the installed version."""

    version: SemVer
    reason: ConsoleUpdateFailureReason
    release_page_url: str


ConsoleUpdateState = (
    ConsoleUpdateIdle
    | ConsoleUpdateDownloading
    | ConsoleUpdatePreparing
    | ConsoleUpdateReady
    | ConsoleUpdateRestarting
    | ConsoleUpdateFailed
)
