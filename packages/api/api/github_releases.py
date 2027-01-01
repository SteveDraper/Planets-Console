"""GitHub Releases of the Planets Console repository: addresses and the latest-release read."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx

from api.console_release import SemVer, release_tag
from api.exceptions import GitHubRateLimitedError, UpstreamGitHubError
from api.httpx_errors import safe_httpx_error_summary
from api.models.github_release import GitHubRelease
from api.serialization.github_release import github_release_from_json

_REPOSITORY = "SteveDraper/Planets-Console"
_LATEST_RELEASE_URL = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
_REQUEST_HEADERS = {
    "Accept": "application/vnd.github+json",
    # GitHub refuses requests without a User-Agent. It names the app, not the user or install.
    "User-Agent": "Planets-Console",
}
_TIMEOUT_SECONDS = 10.0


def release_page_url(version: SemVer) -> str:
    """Address of the GitHub page that holds a release's notes and downloads."""
    return f"https://github.com/{_REPOSITORY}/releases/tag/{release_tag(version)}"


def fetch_latest_release() -> GitHubRelease:
    """Read the newest release that is neither a draft nor a prerelease, in one attempt.

    Raises ``GitHubRateLimitedError`` when GitHub asks the caller to wait, and
    ``UpstreamGitHubError`` for any other failure.
    """
    try:
        response = httpx.get(
            _LATEST_RELEASE_URL,
            headers=_REQUEST_HEADERS,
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
