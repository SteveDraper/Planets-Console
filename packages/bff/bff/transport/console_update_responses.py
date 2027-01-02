"""BFF transport models for console updates: one per check outcome and per update state."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, assert_never

from api.models.console_update import (
    ConsoleInstallerMissing,
    ConsoleUpdateAvailable,
    ConsoleUpdateCheck,
    ConsoleUpdateDownloading,
    ConsoleUpdateFailed,
    ConsoleUpdateFailureReason,
    ConsoleUpdateIdle,
    ConsoleUpdatePreparing,
    ConsoleUpdateRateLimited,
    ConsoleUpdateReady,
    ConsoleUpdateRestarting,
    ConsoleUpdateState,
    ConsoleUpdateUnavailable,
    ConsoleUpToDate,
)
from pydantic import BaseModel, Field

_ReleasePageUrl = Annotated[
    str, Field(description="GitHub page with the release notes and downloads.")
]


class ConsoleUpToDateResponse(BaseModel):
    """No release is newer than the installed version."""

    status: Literal["up_to_date"] = "up_to_date"
    installedVersion: str


class _NewerReleaseResponse(BaseModel):
    installedVersion: str
    latestVersion: str
    publishedAt: datetime
    releasePageUrl: _ReleasePageUrl


class ConsoleUpdateAvailableResponse(_NewerReleaseResponse):
    """A newer release has an installer for this computer."""

    status: Literal["update_available"] = "update_available"
    downloadSizeBytes: int
    canInstall: bool = Field(
        description="Whether the console can install it, rather than only link to the download."
    )


class ConsoleInstallerMissingResponse(_NewerReleaseResponse):
    """A newer release has no installer for this computer."""

    status: Literal["no_installer"] = "no_installer"


class ConsoleUpdateRateLimitedResponse(BaseModel):
    """GitHub asked for a wait before the next check."""

    status: Literal["rate_limited"] = "rate_limited"
    retryAt: datetime | None = Field(
        description="When to check again, or null when GitHub did not say."
    )


class ConsoleUpdateUnavailableResponse(BaseModel):
    """The latest release could not be read from GitHub."""

    status: Literal["unavailable"] = "unavailable"


ConsoleUpdateCheckResponse = Annotated[
    ConsoleUpToDateResponse
    | ConsoleUpdateAvailableResponse
    | ConsoleInstallerMissingResponse
    | ConsoleUpdateRateLimitedResponse
    | ConsoleUpdateUnavailableResponse,
    Field(discriminator="status"),
]


def console_update_check_response(check: ConsoleUpdateCheck) -> ConsoleUpdateCheckResponse:
    match check:
        case ConsoleUpToDate():
            return ConsoleUpToDateResponse(installedVersion=str(check.installed_version))
        case ConsoleUpdateAvailable():
            return ConsoleUpdateAvailableResponse(
                installedVersion=str(check.installed_version),
                latestVersion=str(check.latest_version),
                publishedAt=check.published_at,
                releasePageUrl=check.release_page_url,
                downloadSizeBytes=check.download_size_bytes,
                canInstall=check.can_install,
            )
        case ConsoleInstallerMissing():
            return ConsoleInstallerMissingResponse(
                installedVersion=str(check.installed_version),
                latestVersion=str(check.latest_version),
                publishedAt=check.published_at,
                releasePageUrl=check.release_page_url,
            )
        case ConsoleUpdateRateLimited():
            return ConsoleUpdateRateLimitedResponse(retryAt=check.retry_at)
        case ConsoleUpdateUnavailable():
            return ConsoleUpdateUnavailableResponse()
        case _:
            assert_never(check)


class ConsoleUpdateIdleResponse(BaseModel):
    """No update is under way."""

    status: Literal["idle"] = "idle"


class ConsoleUpdateDownloadingResponse(BaseModel):
    """The installer is being downloaded."""

    status: Literal["downloading"] = "downloading"
    version: str
    receivedBytes: int
    totalBytes: int


class ConsoleUpdatePreparingResponse(BaseModel):
    """The downloaded installer is being unpacked and checked."""

    status: Literal["preparing"] = "preparing"
    version: str


class ConsoleUpdateReadyResponse(BaseModel):
    """The new version waits for a restart to be installed."""

    status: Literal["ready"] = "ready"
    version: str


class ConsoleUpdateRestartingResponse(BaseModel):
    """The console is about to exit, and the new version will open. Final."""

    status: Literal["restarting"] = "restarting"
    version: str


class ConsoleUpdateFailedResponse(BaseModel):
    """The update ended without changing the installed version."""

    status: Literal["failed"] = "failed"
    version: str
    reason: ConsoleUpdateFailureReason
    releasePageUrl: _ReleasePageUrl


ConsoleUpdateStateResponse = Annotated[
    ConsoleUpdateIdleResponse
    | ConsoleUpdateDownloadingResponse
    | ConsoleUpdatePreparingResponse
    | ConsoleUpdateReadyResponse
    | ConsoleUpdateRestartingResponse
    | ConsoleUpdateFailedResponse,
    Field(discriminator="status"),
]


def console_update_state_response(state: ConsoleUpdateState) -> ConsoleUpdateStateResponse:
    match state:
        case ConsoleUpdateIdle():
            return ConsoleUpdateIdleResponse()
        case ConsoleUpdateDownloading():
            return ConsoleUpdateDownloadingResponse(
                version=str(state.version),
                receivedBytes=state.received_bytes,
                totalBytes=state.total_bytes,
            )
        case ConsoleUpdatePreparing():
            return ConsoleUpdatePreparingResponse(version=str(state.version))
        case ConsoleUpdateReady():
            return ConsoleUpdateReadyResponse(version=str(state.version))
        case ConsoleUpdateRestarting():
            return ConsoleUpdateRestartingResponse(version=str(state.version))
        case ConsoleUpdateFailed():
            return ConsoleUpdateFailedResponse(
                version=str(state.version),
                reason=state.reason,
                releasePageUrl=state.release_page_url,
            )
        case _:
            assert_never(state)
