"""Compare the installed console package with the latest GitHub Release."""

from __future__ import annotations

import logging

from api.console_release import (
    ConsolePlatform,
    SemVer,
    installer_asset_name,
    version_from_release_tag,
)
from api.exceptions import GitHubRateLimitedError, UpstreamGitHubError
from api.github_releases import fetch_latest_release, release_page_url
from api.models.console_update import (
    ConsoleInstallerMissing,
    ConsoleUpdateAvailable,
    ConsoleUpdateCheck,
    ConsoleUpdateRateLimited,
    ConsoleUpdateUnavailable,
    ConsoleUpToDate,
)
from api.models.github_release import GitHubRelease

logger = logging.getLogger(__name__)


class ConsoleUpdater:
    """Finds updates for the installed console package this process runs from."""

    def __init__(self, version: SemVer, platform: ConsolePlatform) -> None:
        self.version = version
        self.platform = platform

    def check(self) -> ConsoleUpdateCheck:
        """Ask GitHub for the latest release and compare it with the installed version."""
        try:
            release = fetch_latest_release()
            latest_version = _release_version(release)
        except GitHubRateLimitedError as exc:
            return ConsoleUpdateRateLimited(retry_at=exc.retry_at)
        except UpstreamGitHubError as exc:
            logger.warning("Console update check failed: %s", exc)
            return ConsoleUpdateUnavailable()
        return self._compare_with_release(release, latest_version)

    def _compare_with_release(
        self, release: GitHubRelease, latest_version: SemVer
    ) -> ConsoleUpdateCheck:
        if latest_version <= self.version:
            return ConsoleUpToDate(installed_version=self.version)
        installer_name = installer_asset_name(latest_version, self.platform)
        installer = next((asset for asset in release.assets if asset.name == installer_name), None)
        if installer is None:
            return ConsoleInstallerMissing(
                installed_version=self.version,
                latest_version=latest_version,
                published_at=release.published_at,
                release_page_url=release_page_url(latest_version),
            )
        return ConsoleUpdateAvailable(
            installed_version=self.version,
            latest_version=latest_version,
            published_at=release.published_at,
            release_page_url=release_page_url(latest_version),
            download_size_bytes=installer.size,
        )


def _release_version(release: GitHubRelease) -> SemVer:
    try:
        return version_from_release_tag(release.tag_name)
    except ValueError as exc:
        raise UpstreamGitHubError(f"GitHub latest release has an unusable tag: {exc}") from exc
