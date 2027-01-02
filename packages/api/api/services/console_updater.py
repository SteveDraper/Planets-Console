"""Find a newer console package on GitHub, download it, and have it installed."""

from __future__ import annotations

import errno
import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from api.console_installer import ConsoleInstaller, ConsoleInstallError, PreparedConsoleUpdate
from api.console_release import (
    ConsolePlatform,
    SemVer,
    installer_asset_name,
    version_from_release_tag,
)
from api.exceptions import (
    ConflictError,
    GitHubDownloadCorruptError,
    GitHubRateLimitedError,
    UpstreamGitHubError,
)
from api.github_releases import (
    download_release_asset,
    fetch_latest_release,
    release_asset_sha256,
    release_asset_url,
    release_page_url,
)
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
from api.models.github_release import GitHubRelease, GitHubReleaseAsset

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Offer:
    """A release that can be installed, as the last successful check found it."""

    version: SemVer
    asset_name: str
    size: int
    sha256: str
    installer: ConsoleInstaller


@dataclass(frozen=True)
class _Attempt:
    """One run of downloading and preparing an offer, on its own thread.

    It may change the updater's state only while it is the updater's current attempt. Compare
    attempts with ``is``: two attempts at the same offer are equal.
    """

    offer: _Offer


class _AttemptCancelled(Exception):
    """Ends a cancelled attempt's work."""


@dataclass
class _StagedUpdate:
    """What a finished attempt leaves for the restart. Kept until the process exits."""

    offer: _Offer
    workspace: Path
    prepared: PreparedConsoleUpdate
    is_restart_claimed: bool = False


class ConsoleUpdater:
    """Finds and installs updates for the installed console package this process runs from.

    Holds the one update state of the process. Commands return the state that they leave, and
    one that does not apply to the current state changes nothing. Without an ``installer``,
    updates are found but cannot be installed. ``failed_version`` is an update that an earlier
    process could not install: the updater starts with that failure.

    ``_lock`` guards the state and the fields beside it. No I/O and no installer call happens
    under it.
    """

    def __init__(
        self,
        version: SemVer,
        platform: ConsolePlatform,
        installer: ConsoleInstaller | None = None,
        failed_version: SemVer | None = None,
    ) -> None:
        self.version = version
        self.platform = platform
        self._installer = installer
        self._lock = threading.Lock()
        self._offer: _Offer | None = None
        self._state: ConsoleUpdateState = (
            ConsoleUpdateIdle()
            if failed_version is None
            else _failed(failed_version, ConsoleUpdateFailureReason.INSTALL_FAILED)
        )
        self._attempt: _Attempt | None = None
        """The attempt under way: set exactly while downloading or preparing."""
        self._staged: _StagedUpdate | None = None
        """Set exactly while ready or restarting."""

    def check(self) -> ConsoleUpdateCheck:
        """Ask GitHub for the latest release and compare it with the installed version.

        A successful check replaces the offer that ``start`` accepts.
        """
        try:
            release = fetch_latest_release()
            latest_version = _release_version(release)
        except GitHubRateLimitedError as exc:
            return ConsoleUpdateRateLimited(retry_at=exc.retry_at)
        except UpstreamGitHubError as exc:
            logger.warning("Console update check failed: %s", exc)
            return ConsoleUpdateUnavailable()
        outcome, offer = self._compare_with_release(release, latest_version)
        with self._lock:
            self._offer = offer
        return outcome

    @property
    def state(self) -> ConsoleUpdateState:
        with self._lock:
            return self._state

    def start(self, version: SemVer) -> ConsoleUpdateState:
        """Begin to download and prepare ``version``, or join the update already under way.

        Raises ``ConflictError`` when idle and ``version`` is not what the last check offered.
        """
        with self._lock:
            if not isinstance(self._state, ConsoleUpdateIdle):
                return self._state
            offer = self._offer
            if offer is None or offer.version != version:
                raise ConflictError(
                    f"Version {version} is not the latest update found. Check for updates again."
                )
            attempt = _Attempt(offer)
            # Started first, so that a thread that cannot start leaves the state as it was.
            # The attempt cannot change the state before this lock is released.
            threading.Thread(
                target=self._run_attempt, args=(attempt,), name="console-update", daemon=True
            ).start()
            self._attempt = attempt
            self._state = _downloading(offer, received_bytes=0)
            return self._state

    def cancel(self) -> ConsoleUpdateState:
        """Abandon a download or preparation. Its thread removes its files when it notices."""
        with self._lock:
            if self._attempt is not None:
                self._attempt = None
                self._state = ConsoleUpdateIdle()
            return self._state

    def dismiss(self) -> ConsoleUpdateState:
        """Clear a failure, so that an update can be started again."""
        with self._lock:
            if isinstance(self._state, ConsoleUpdateFailed):
                self._state = ConsoleUpdateIdle()
            return self._state

    def restart(self) -> ConsoleUpdateState:
        """Restart into the prepared version.

        The state stays ready until the restart is certain, so restarting is final.
        """
        with self._lock:
            staged = self._staged
            if staged is None or staged.is_restart_claimed:
                return self._state
            staged.is_restart_claimed = True
        version = staged.offer.version
        try:
            staged.prepared.restart()
        except Exception:
            logger.exception("Console could not restart to install version %s", version)
            _discard_workspace(staged.offer.installer, staged.workspace)
            with self._lock:
                self._staged = None
                self._state = _failed(version, ConsoleUpdateFailureReason.RESTART_FAILED)
                return self._state
        with self._lock:
            self._state = ConsoleUpdateRestarting(version=version)
            return self._state

    def _compare_with_release(
        self, release: GitHubRelease, latest_version: SemVer
    ) -> tuple[ConsoleUpdateCheck, _Offer | None]:
        if latest_version <= self.version:
            return ConsoleUpToDate(installed_version=self.version), None
        installer_name = installer_asset_name(latest_version, self.platform)
        asset = next((asset for asset in release.assets if asset.name == installer_name), None)
        if asset is None:
            missing = ConsoleInstallerMissing(
                installed_version=self.version,
                latest_version=latest_version,
                published_at=release.published_at,
                release_page_url=release_page_url(latest_version),
            )
            return missing, None
        offer = self._installable_offer(latest_version, asset)
        available = ConsoleUpdateAvailable(
            installed_version=self.version,
            latest_version=latest_version,
            published_at=release.published_at,
            release_page_url=release_page_url(latest_version),
            download_size_bytes=asset.size,
            can_install=offer is not None,
        )
        return available, offer

    def _installable_offer(self, version: SemVer, asset: GitHubReleaseAsset) -> _Offer | None:
        """The offer, or None when this platform has no installer or the file cannot be checked."""
        sha256 = release_asset_sha256(asset)
        if self._installer is None or sha256 is None:
            return None
        return _Offer(
            version=version,
            asset_name=asset.name,
            size=asset.size,
            sha256=sha256,
            installer=self._installer,
        )

    def _run_attempt(self, attempt: _Attempt) -> None:
        offer = attempt.offer
        try:
            workspace = offer.installer.open_workspace()
            try:
                self._download_and_prepare(attempt, workspace)
            except Exception:
                _discard_workspace(offer.installer, workspace)
                raise
        except _AttemptCancelled:
            logger.info("Console update to %s was cancelled", offer.version)
        except Exception as exc:
            self._fail_attempt(attempt, exc)

    def _download_and_prepare(self, attempt: _Attempt, workspace: Path) -> None:
        offer = attempt.offer

        def publish_progress(received_bytes: int) -> None:
            self._publish(attempt, _downloading(offer, received_bytes))

        publish_progress(0)
        installer_file = workspace / offer.asset_name
        download_release_asset(
            release_asset_url(offer.version, offer.asset_name),
            installer_file,
            size=offer.size,
            sha256=offer.sha256,
            on_progress=publish_progress,
        )
        self._publish(attempt, ConsoleUpdatePreparing(version=offer.version))
        prepared = offer.installer.prepare(installer_file, offer.version, workspace)
        with self._lock:
            if self._attempt is not attempt:
                raise _AttemptCancelled
            self._attempt = None
            self._staged = _StagedUpdate(offer, workspace, prepared)
            self._state = ConsoleUpdateReady(version=offer.version)

    def _publish(self, attempt: _Attempt, state: ConsoleUpdateState) -> None:
        """Show the attempt's progress. Raises ``_AttemptCancelled`` once it is cancelled."""
        with self._lock:
            if self._attempt is not attempt:
                raise _AttemptCancelled
            self._state = state

    def _fail_attempt(self, attempt: _Attempt, error: Exception) -> None:
        version = attempt.offer.version
        reason = _failure_reason(error)
        if reason is ConsoleUpdateFailureReason.UNEXPECTED:
            logger.error("Console update to %s failed", version, exc_info=error)
        else:
            logger.warning("Console update to %s failed (%s): %s", version, reason, error)
        with self._lock:
            if self._attempt is not attempt:
                return
            self._attempt = None
            self._state = _failed(version, reason)


def _downloading(offer: _Offer, received_bytes: int) -> ConsoleUpdateDownloading:
    return ConsoleUpdateDownloading(
        version=offer.version, received_bytes=received_bytes, total_bytes=offer.size
    )


def _failed(version: SemVer, reason: ConsoleUpdateFailureReason) -> ConsoleUpdateFailed:
    return ConsoleUpdateFailed(
        version=version, reason=reason, release_page_url=release_page_url(version)
    )


def _failure_reason(error: Exception) -> ConsoleUpdateFailureReason:
    match error:
        case ConsoleInstallError():
            return error.reason
        case GitHubDownloadCorruptError():
            return ConsoleUpdateFailureReason.DOWNLOAD_CORRUPT
        case UpstreamGitHubError():
            return ConsoleUpdateFailureReason.DOWNLOAD_FAILED
        case OSError(errno=errno.ENOSPC):
            return ConsoleUpdateFailureReason.DISK_FULL
        case _:
            return ConsoleUpdateFailureReason.UNEXPECTED


def _discard_workspace(installer: ConsoleInstaller, workspace: Path) -> None:
    """Delete an update's files. What cannot be deleted is left for the next launch."""
    try:
        installer.discard_workspace(workspace)
    except Exception:
        logger.exception("Console update files could not be removed")


def _release_version(release: GitHubRelease) -> SemVer:
    try:
        return version_from_release_tag(release.tag_name)
    except ValueError as exc:
        raise UpstreamGitHubError(f"GitHub latest release has an unusable tag: {exc}") from exc
