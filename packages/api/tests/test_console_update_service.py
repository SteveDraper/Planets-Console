"""Console update check: every outcome, with GitHub replaced at httpx's transport."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from api import config as api_config
from api.config import ApiConfig, InstalledConsolePackage
from api.console_release import ConsolePlatform, SemVer, installer_asset_name
from api.exceptions import NotFoundError
from api.models.console_update import (
    ConsoleInstallerMissing,
    ConsoleUpdateAvailable,
    ConsoleUpdateRateLimited,
    ConsoleUpdateUnavailable,
    ConsoleUpToDate,
)
from api.services.console_update_service import (
    can_check_for_console_update,
    check_for_console_update,
)

_INSTALLED = SemVer(0, 1, 9)
_NEWER = SemVer(0, 1, 12)
_PUBLISHED_AT = datetime(2026, 12, 30, 0, 40, 23, tzinfo=UTC)
_LATEST_RELEASE_URL = "https://api.github.com/repos/SteveDraper/Planets-Console/releases/latest"
_RELEASE_PAGE_URL = "https://github.com/SteveDraper/Planets-Console/releases/tag/v0.1.12"
_INSTALLER_SIZES = {
    ConsolePlatform.MACOS_ARM64: 80_370_018,
    ConsolePlatform.WINDOWS_X64: 91_000_000,
}

GitHubReply = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _restore_config(monkeypatch):
    monkeypatch.setattr(api_config, "_config", None)


@pytest.fixture
def github(monkeypatch) -> Callable[[GitHubReply], list[httpx.Request]]:
    """Answer every httpx request with ``reply``; returns the list of requests made."""

    def answer_with(reply: GitHubReply) -> list[httpx.Request]:
        requests: list[httpx.Request] = []

        def handle_request(_transport, request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return reply(request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_request)
        return requests

    return answer_with


def _install(platform: ConsolePlatform = ConsolePlatform.MACOS_ARM64) -> None:
    api_config.set_config(
        ApiConfig(installed_console_package=InstalledConsolePackage(_INSTALLED, platform))
    )


def _release(
    version: SemVer, platforms: tuple[ConsolePlatform, ...] = tuple(ConsolePlatform)
) -> GitHubReply:
    payload = {
        "tag_name": f"v{version}",
        "published_at": "2026-12-30T00:40:23Z",
        "html_url": "https://example.com/not-the-release-page",
        "assets": [
            {"name": installer_asset_name(version, platform), "size": _INSTALLER_SIZES[platform]}
            for platform in platforms
        ],
    }
    return lambda _request: httpx.Response(200, json=payload)


def test_nothing_installed_refuses_without_asking_github(github):
    requests = github(_release(_NEWER))
    assert not can_check_for_console_update()
    with pytest.raises(NotFoundError):
        check_for_console_update()
    assert requests == []


@pytest.mark.parametrize("platform", ConsolePlatform)
def test_newer_release_offers_the_installer_for_this_platform(github, platform):
    _install(platform)
    requests = github(_release(_NEWER))

    assert can_check_for_console_update()
    assert check_for_console_update() == ConsoleUpdateAvailable(
        installed_version=_INSTALLED,
        latest_version=_NEWER,
        published_at=_PUBLISHED_AT,
        release_page_url=_RELEASE_PAGE_URL,
        download_size_bytes=_INSTALLER_SIZES[platform],
    )
    [request] = requests
    assert request.method == "GET"
    assert str(request.url) == _LATEST_RELEASE_URL
    assert request.headers["User-Agent"] == "Planets-Console"
    assert set(request.extensions["timeout"].values()) == {10.0}


def test_a_moved_repository_is_followed_to_its_latest_release(github):
    _install()
    moved_url = "https://api.github.com/repositories/123/releases/latest"
    release = _release(_NEWER)

    def reply(request: httpx.Request) -> httpx.Response:
        if str(request.url) == moved_url:
            return release(request)
        return httpx.Response(301, headers={"Location": moved_url})

    requests = github(reply)
    assert isinstance(check_for_console_update(), ConsoleUpdateAvailable)
    assert [str(request.url) for request in requests] == [_LATEST_RELEASE_URL, moved_url]


def test_a_redirect_loop_is_unavailable(github, caplog):
    _install()
    github(lambda request: httpx.Response(301, headers={"Location": str(request.url)}))
    with caplog.at_level(logging.WARNING, logger="api.services.console_update_service"):
        assert check_for_console_update() == ConsoleUpdateUnavailable()
    assert "TooManyRedirects" in caplog.text


@pytest.mark.parametrize("platforms", [(), (ConsolePlatform.WINDOWS_X64,)])
def test_newer_release_without_this_platforms_installer(github, platforms):
    _install(ConsolePlatform.MACOS_ARM64)
    github(_release(_NEWER, platforms))
    assert check_for_console_update() == ConsoleInstallerMissing(
        installed_version=_INSTALLED,
        latest_version=_NEWER,
        published_at=_PUBLISHED_AT,
        release_page_url=_RELEASE_PAGE_URL,
    )


@pytest.mark.parametrize("latest", [_INSTALLED, SemVer(0, 1, 8)])
@pytest.mark.parametrize("platforms", [tuple(ConsolePlatform), ()])
def test_equal_or_older_release_is_up_to_date_with_or_without_an_installer(
    github, latest, platforms
):
    _install()
    github(_release(latest, platforms))
    assert check_for_console_update() == ConsoleUpToDate(installed_version=_INSTALLED)


@pytest.mark.parametrize(
    ("status", "headers", "retry_at"),
    [
        (
            403,
            {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1798820341"},
            datetime.fromtimestamp(1798820341, UTC),
        ),
        (403, {"X-RateLimit-Remaining": "0"}, None),
        (429, {}, None),
        (429, {"X-RateLimit-Remaining": "12", "X-RateLimit-Reset": "1798820341"}, None),
        (429, {"Retry-After": "soon"}, None),
        (429, {"Retry-After": "9" * 30}, None),
    ],
)
def test_rate_limited_reports_when_to_retry_if_github_says(github, status, headers, retry_at):
    _install()
    requests = github(lambda _request: httpx.Response(status, headers=headers))
    assert check_for_console_update() == ConsoleUpdateRateLimited(retry_at=retry_at)
    assert len(requests) == 1


@pytest.mark.parametrize("status", [403, 429])
def test_rate_limited_counts_retry_after_from_now(github, status):
    _install()
    github(lambda _request: httpx.Response(status, headers={"Retry-After": "60"}))
    earliest = datetime.now(UTC) + timedelta(seconds=60)
    check = check_for_console_update()
    latest = datetime.now(UTC) + timedelta(seconds=60)
    assert isinstance(check, ConsoleUpdateRateLimited)
    assert check.retry_at is not None
    assert earliest <= check.retry_at <= latest


def _raise_read_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def _raise_connect_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("offline", request=request)


@pytest.mark.parametrize(
    ("reply", "logged"),
    [
        (_raise_read_timeout, "ReadTimeout"),
        (_raise_connect_error, "ConnectError"),
        (lambda _request: httpx.Response(403), "HTTP 403"),
        (lambda _request: httpx.Response(404), "HTTP 404"),
        (lambda _request: httpx.Response(503), "HTTP 503"),
        (lambda _request: httpx.Response(200, text="<html>"), "not valid JSON"),
        (lambda _request: httpx.Response(200, json={"tag_name": "v0.1.12"}), "unexpected shape"),
        (
            lambda _request: httpx.Response(
                200,
                json={"tag_name": "nightly", "published_at": "2026-12-30T00:40:23Z", "assets": []},
            ),
            "unusable tag",
        ),
    ],
)
def test_other_failures_are_unavailable_logged_and_not_retried(github, caplog, reply, logged):
    _install()
    requests = github(reply)
    with caplog.at_level(logging.WARNING, logger="api.services.console_update_service"):
        assert check_for_console_update() == ConsoleUpdateUnavailable()
    [record] = caplog.records
    assert logged in record.getMessage()
    assert len(requests) == 1
