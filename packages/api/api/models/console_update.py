"""Outcomes of comparing the installed console package with the latest release."""

from dataclasses import dataclass
from datetime import datetime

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
