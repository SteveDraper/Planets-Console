"""Console update check: every outcome, with GitHub replaced at httpx's transport."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest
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
    get_console_updater,
    install_console_updater,
    reset_console_updater_for_tests,
)
from api.services.console_updater import ConsoleUpdater

from tests.console_installer_fakes import FakeConsoleInstaller
from tests.github_transport_fixtures import GitHubReply

_INSTALLED = SemVer(0, 1, 9)
_NEWER = SemVer(0, 1, 12)
_PUBLISHED_AT = datetime(2026, 12, 30, 0, 40, 23, tzinfo=UTC)
_LATEST_RELEASE_URL = "https://api.github.com/repos/SteveDraper/Planets-Console/releases/latest"
_RELEASE_PAGE_URL = "https://github.com/SteveDraper/Planets-Console/releases/tag/v0.1.12"
_INSTALLER_SIZES = {
    ConsolePlatform.MACOS_ARM64: 80_370_018,
    ConsolePlatform.WINDOWS_X64: 91_000_000,
}


@pytest.fixture(autouse=True)
def _empty_updater_slot():
    yield
    reset_console_updater_for_tests()


def _install(platform: ConsolePlatform = ConsolePlatform.MACOS_ARM64) -> None:
    install_console_updater(ConsoleUpdater(_INSTALLED, platform))


def _release(
    version: SemVer,
    platforms: tuple[ConsolePlatform, ...] = tuple(ConsolePlatform),
    asset_fields: dict[str, object] | None = None,
) -> GitHubReply:
    payload = {
        "tag_name": f"v{version}",
        "published_at": "2026-12-30T00:40:23Z",
        "html_url": "https://example.com/not-the-release-page",
        "assets": [
            {
                "name": installer_asset_name(version, platform),
                "size": _INSTALLER_SIZES[platform],
                **(asset_fields or {}),
            }
            for platform in platforms
        ],
    }
    return lambda _request: httpx.Response(200, json=payload)


def test_nothing_installed_refuses_without_asking_github(github):
    requests = github(_release(_NEWER))
    assert not can_check_for_console_update()
    with pytest.raises(NotFoundError):
        get_console_updater()
    assert requests == []


@pytest.mark.parametrize("platform", ConsolePlatform)
def test_newer_release_offers_the_installer_for_this_platform(github, platform):
    _install(platform)
    requests = github(_release(_NEWER))

    assert can_check_for_console_update()
    assert get_console_updater().check() == ConsoleUpdateAvailable(
        installed_version=_INSTALLED,
        latest_version=_NEWER,
        published_at=_PUBLISHED_AT,
        release_page_url=_RELEASE_PAGE_URL,
        download_size_bytes=_INSTALLER_SIZES[platform],
        can_install=False,
    )
    [request] = requests
    assert request.method == "GET"
    assert str(request.url) == _LATEST_RELEASE_URL
    assert request.headers["User-Agent"] == "Planets-Console"
    assert set(request.extensions["timeout"].values()) == {10.0}


@pytest.mark.parametrize(
    ("asset_fields", "can_install"),
    [
        ({"digest": f"sha256:{'0a' * 32}"}, True),
        ({"digest": f"sha256:{'0A' * 32}"}, True),
        ({}, False),
        ({"digest": None}, False),
        ({"digest": ""}, False),
        ({"digest": "0a" * 32}, False),
        ({"digest": f"sha512:{'0a' * 32}"}, False),
        ({"digest": f"sha256:{'0a' * 31}"}, False),
        ({"digest": f"sha256:{'0g' * 32}"}, False),
        ({"digest": f"sha256:{'0a' * 32}\n"}, False),
    ],
)
def test_only_a_release_with_a_sha256_digest_can_be_installed(
    github, tmp_path, asset_fields, can_install
):
    updater = ConsoleUpdater(
        _INSTALLED, ConsolePlatform.MACOS_ARM64, FakeConsoleInstaller(tmp_path)
    )
    github(_release(_NEWER, asset_fields=asset_fields))
    check = updater.check()
    assert isinstance(check, ConsoleUpdateAvailable)
    assert check.can_install is can_install


def test_nothing_can_be_installed_without_an_installer_for_the_platform(github):
    _install()
    github(_release(_NEWER, asset_fields={"digest": f"sha256:{'0a' * 32}"}))
    check = get_console_updater().check()
    assert isinstance(check, ConsoleUpdateAvailable)
    assert not check.can_install


def test_a_moved_repository_is_followed_to_its_latest_release(github):
    _install()
    moved_url = "https://api.github.com/repositories/123/releases/latest"
    release = _release(_NEWER)

    def reply(request: httpx.Request) -> httpx.Response:
        if str(request.url) == moved_url:
            return release(request)
        return httpx.Response(301, headers={"Location": moved_url})

    requests = github(reply)
    assert isinstance(get_console_updater().check(), ConsoleUpdateAvailable)
    assert [str(request.url) for request in requests] == [_LATEST_RELEASE_URL, moved_url]


def test_a_redirect_loop_is_unavailable(github, caplog):
    _install()
    github(lambda request: httpx.Response(301, headers={"Location": str(request.url)}))
    with caplog.at_level(logging.WARNING, logger="api.services.console_updater"):
        assert get_console_updater().check() == ConsoleUpdateUnavailable()
    assert "TooManyRedirects" in caplog.text


@pytest.mark.parametrize("platforms", [(), (ConsolePlatform.WINDOWS_X64,)])
def test_newer_release_without_this_platforms_installer(github, platforms):
    _install(ConsolePlatform.MACOS_ARM64)
    github(_release(_NEWER, platforms))
    assert get_console_updater().check() == ConsoleInstallerMissing(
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
    assert get_console_updater().check() == ConsoleUpToDate(installed_version=_INSTALLED)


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
    assert get_console_updater().check() == ConsoleUpdateRateLimited(retry_at=retry_at)
    assert len(requests) == 1


@pytest.mark.parametrize("status", [403, 429])
def test_rate_limited_counts_retry_after_from_now(github, status):
    _install()
    github(lambda _request: httpx.Response(status, headers={"Retry-After": "60"}))
    earliest = datetime.now(UTC) + timedelta(seconds=60)
    check = get_console_updater().check()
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
    with caplog.at_level(logging.WARNING, logger="api.services.console_updater"):
        assert get_console_updater().check() == ConsoleUpdateUnavailable()
    [record] = caplog.records
    assert logged in record.getMessage()
    assert len(requests) == 1
