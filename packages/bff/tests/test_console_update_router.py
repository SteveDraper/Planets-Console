"""BFF console update check: one JSON shape per outcome, and no request until asked."""

import subprocess
import sys
from datetime import UTC, datetime

import pytest
from api import config as api_config
from api.console_release import ConsolePlatform, SemVer
from api.models.console_update import (
    ConsoleInstallerMissing,
    ConsoleUpdateAvailable,
    ConsoleUpdateRateLimited,
    ConsoleUpdateUnavailable,
    ConsoleUpToDate,
)
from api.services.console_update_service import (
    install_console_updater,
    reset_console_updater_for_tests,
)
from api.services.console_updater import ConsoleUpdater
from api.storage_factory import clear_backend_cache
from bff.app import app
from fastapi.testclient import TestClient

client = TestClient(app)

_NEWER_RELEASE = {
    "installed_version": SemVer(0, 1, 9),
    "latest_version": SemVer(0, 1, 12),
    "published_at": datetime(2026, 12, 30, 0, 40, 23, tzinfo=UTC),
    "release_page_url": "https://github.com/SteveDraper/Planets-Console/releases/tag/v0.1.12",
}
_NEWER_RELEASE_JSON = {
    "installedVersion": "0.1.9",
    "latestVersion": "0.1.12",
    "publishedAt": "2026-12-30T00:40:23Z",
    "releasePageUrl": "https://github.com/SteveDraper/Planets-Console/releases/tag/v0.1.12",
}


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    clear_backend_cache()
    monkeypatch.setattr(api_config, "_config", api_config.ApiConfig())
    yield
    reset_console_updater_for_tests()
    clear_backend_cache()


@pytest.mark.parametrize(
    ("check", "expected"),
    [
        (
            ConsoleUpToDate(installed_version=SemVer(0, 1, 12)),
            {"status": "up_to_date", "installedVersion": "0.1.12"},
        ),
        (
            ConsoleUpdateAvailable(
                **_NEWER_RELEASE, download_size_bytes=80370018, can_install=False
            ),
            {
                "status": "update_available",
                **_NEWER_RELEASE_JSON,
                "downloadSizeBytes": 80370018,
            },
        ),
        (
            ConsoleInstallerMissing(**_NEWER_RELEASE),
            {"status": "no_installer", **_NEWER_RELEASE_JSON},
        ),
        (
            ConsoleUpdateRateLimited(retry_at=datetime(2027, 1, 1, 16, 19, 1, tzinfo=UTC)),
            {"status": "rate_limited", "retryAt": "2027-01-01T16:19:01Z"},
        ),
        (
            ConsoleUpdateRateLimited(retry_at=None),
            {"status": "rate_limited", "retryAt": None},
        ),
        (ConsoleUpdateUnavailable(), {"status": "unavailable"}),
    ],
)
def test_check_response_per_outcome(monkeypatch, check, expected):
    install_console_updater(ConsoleUpdater(SemVer(0, 1, 9), ConsolePlatform.MACOS_ARM64))
    monkeypatch.setattr(ConsoleUpdater, "check", lambda _updater: check)
    response = client.get("/console-update/check")
    assert response.status_code == 200
    assert response.json() == expected


def test_check_is_404_when_nothing_is_installed():
    response = client.get("/console-update/check")
    assert response.status_code == 404


_IMPORT_AND_BOOTSTRAP_OFFLINE = """
import httpx

def refuse(_transport, request):
    raise SystemExit(f"unexpected request to {request.url}")

httpx.HTTPTransport.handle_request = refuse

from api.console_release import ConsolePlatform, SemVer
from api.services.console_update_service import install_console_updater
from api.services.console_updater import ConsoleUpdater
from bff.app import app
from fastapi.testclient import TestClient

install_console_updater(ConsoleUpdater(SemVer(0, 1, 9), ConsolePlatform.MACOS_ARM64))
response = TestClient(app).get("/shell/bootstrap")
assert response.json()["canCheckForUpdates"] is True
"""


def test_import_and_bootstrap_make_no_outgoing_request():
    completed = subprocess.run(
        [sys.executable, "-c", _IMPORT_AND_BOOTSTRAP_OFFLINE],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
