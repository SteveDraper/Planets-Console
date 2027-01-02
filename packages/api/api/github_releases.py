"""GitHub Releases of the Planets Console repository: addresses, latest release and downloads."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from api.console_release import SemVer, release_tag
from api.exceptions import (
    GitHubDownloadCorruptError,
    GitHubRateLimitedError,
    UpstreamGitHubError,
)
from api.httpx_errors import safe_httpx_error_summary
from api.models.github_release import GitHubRelease, GitHubReleaseAsset
from api.serialization.github_release import github_release_from_json

_REPOSITORY = "SteveDraper/Planets-Console"
_LATEST_RELEASE_URL = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
# GitHub refuses requests without a User-Agent. It names the app, not the user or install.
_USER_AGENT_HEADER = {"User-Agent": "Planets-Console"}
_TIMEOUT_SECONDS = 10.0
_DOWNLOAD_TIMEOUT_SECONDS = 30.0
"""How long a download may go without receiving anything."""
_SHA256_DIGEST = re.compile(r"sha256:([0-9a-f]{64})", re.IGNORECASE)


def release_page_url(version: SemVer) -> str:
    """Address of the GitHub page that holds a release's notes and downloads."""
    return f"https://github.com/{_REPOSITORY}/releases/tag/{release_tag(version)}"


def release_asset_url(version: SemVer, asset_name: str) -> str:
    """Address that a release's asset is downloaded from."""
    return f"https://github.com/{_REPOSITORY}/releases/download/{release_tag(version)}/{asset_name}"


def release_asset_sha256(asset: GitHubReleaseAsset) -> str | None:
    """The asset's SHA-256 in lowercase hex, or None when GitHub gives no usable one."""
    match = _SHA256_DIGEST.fullmatch(asset.digest or "")
    return match[1].lower() if match else None


def fetch_latest_release() -> GitHubRelease:
    """Read the newest release that is neither a draft nor a prerelease, in one attempt.

    Raises ``GitHubRateLimitedError`` when GitHub asks the caller to wait, and
    ``UpstreamGitHubError`` for any other failure.
    """
    try:
        response = httpx.get(
            _LATEST_RELEASE_URL,
            headers={"Accept": "application/vnd.github+json", **_USER_AGENT_HEADER},
            timeout=_TIMEOUT_SECONDS,
            # GitHub redirects the old address of a renamed or transferred repository.
            follow_redirects=True,
        )
        if _is_rate_limited(response):
            raise GitHubRateLimitedError(retry_at=_rate_limit_retry_time(response))
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise UpstreamGitHubError(
            f"GitHub latest release request failed: {safe_httpx_error_summary(exc)}"
        ) from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise UpstreamGitHubError("GitHub latest release response is not valid JSON.") from exc
    return github_release_from_json(payload)


def download_release_asset(
    url: str,
    destination: Path,
    *,
    size: int,
    sha256: str,
    on_progress: Callable[[int], None],
) -> None:
    """Download an asset to ``destination`` and check that it is the published file.

    ``on_progress`` gets the number of bytes written so far, after each chunk. An exception
    that it raises, such as to cancel, ends the download and reaches the caller.

    Raises ``GitHubDownloadCorruptError`` when the size or hash differs, and
    ``UpstreamGitHubError`` when the request fails. Whenever this raises, ``destination`` may
    hold part of the file, or a wrong one, for the caller to delete.
    """
    file_hash = hashlib.sha256()
    received_bytes = 0
    try:
        with (
            httpx.stream(
                "GET",
                url,
                headers=_USER_AGENT_HEADER,
                timeout=_DOWNLOAD_TIMEOUT_SECONDS,
                # GitHub redirects each download to its storage host.
                follow_redirects=True,
            ) as response,
            destination.open("wb") as file,
        ):
            response.raise_for_status()
            for chunk in response.iter_bytes():
                received_bytes += len(chunk)
                if received_bytes > size:
                    raise GitHubDownloadCorruptError(f"Download is larger than {size} bytes.")
                file.write(chunk)
                file_hash.update(chunk)
                on_progress(received_bytes)
    except httpx.HTTPError as exc:
        raise UpstreamGitHubError(
            f"GitHub download failed: {safe_httpx_error_summary(exc)}"
        ) from exc
    if received_bytes < size:
        raise GitHubDownloadCorruptError(f"Download is {received_bytes} bytes, not {size}.")
    if file_hash.hexdigest() != sha256:
        raise GitHubDownloadCorruptError("Download does not match its published SHA-256.")


def _is_rate_limited(response: httpx.Response) -> bool:
    """429 always; 403 only with rate-limit headers, as GitHub also uses 403 for refusals."""
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
        return True
    return response.status_code == httpx.codes.FORBIDDEN and (
        _quota_is_spent(response) or "Retry-After" in response.headers
    )


def _quota_is_spent(response: httpx.Response) -> bool:
    return response.headers.get("X-RateLimit-Remaining") == "0"


def _rate_limit_retry_time(response: httpx.Response) -> datetime | None:
    """When GitHub accepts requests again, or None when the response does not say."""
    try:
        if "Retry-After" in response.headers:
            return datetime.now(UTC) + timedelta(seconds=int(response.headers["Retry-After"]))
        if _quota_is_spent(response) and "X-RateLimit-Reset" in response.headers:
            return datetime.fromtimestamp(int(response.headers["X-RateLimit-Reset"]), UTC)
    except ValueError, OverflowError, OSError:
        return None
    return None
