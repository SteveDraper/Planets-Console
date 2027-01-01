"""BFF transport models for the console update check, one per outcome."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, assert_never

from api.models.console_update import (
    ConsoleInstallerMissing,
    ConsoleUpdateAvailable,
    ConsoleUpdateCheck,
    ConsoleUpdateRateLimited,
    ConsoleUpdateUnavailable,
    ConsoleUpToDate,
)
from pydantic import BaseModel, Field


class ConsoleUpToDateResponse(BaseModel):
    """No release is newer than the installed version."""

    status: Literal["up_to_date"] = "up_to_date"
    installedVersion: str


class _NewerReleaseResponse(BaseModel):
    installedVersion: str
    latestVersion: str
    publishedAt: datetime
    releasePageUrl: str = Field(description="GitHub page with the release notes and downloads.")


class ConsoleUpdateAvailableResponse(_NewerReleaseResponse):
    """A newer release has an installer for this computer."""

    status: Literal["update_available"] = "update_available"
    downloadSizeBytes: int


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
