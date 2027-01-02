"""BFF console update routes: one JSON shape per outcome and state, commands only from the SPA."""

import subprocess
import sys
from datetime import UTC, datetime

import httpx
import pytest
from api import config as api_config
from api.console_release import ConsolePlatform, SemVer
from api.models.console_update import (
    ConsoleInstallerMissing,
    ConsoleUpdateAvailable,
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
from api.services.console_update_service import (
    install_console_updater,
    reset_console_updater_for_tests,
)
from api.services.console_updater import ConsoleUpdater
from api.storage_factory import clear_backend_cache
from bff.app import app
from fastapi.testclient import TestClient

_LOOPBACK_ORIGIN = "http://127.0.0.1:8000"

client = TestClient(app, base_url=_LOOPBACK_ORIGIN)

_RELEASE_PAGE_URL = "https://github.com/SteveDraper/Planets-Console/releases/tag/v0.1.12"
_NEWER_RELEASE = {
    "installed_version": SemVer(0, 1, 9),
    "latest_version": SemVer(0, 1, 12),
    "published_at": datetime(2026, 12, 30, 0, 40, 23, tzinfo=UTC),
    "release_page_url": _RELEASE_PAGE_URL,
}
_NEWER_RELEASE_JSON = {
    "installedVersion": "0.1.9",
    "latestVersion": "0.1.12",
    "publishedAt": "2026-12-30T00:40:23Z",
    "releasePageUrl": _RELEASE_PAGE_URL,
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
                "canInstall": False,
            },
        ),
        (
            ConsoleUpdateAvailable(
                **_NEWER_RELEASE, download_size_bytes=80370018, can_install=True
            ),
            {
                "status": "update_available",
                **_NEWER_RELEASE_JSON,
                "downloadSizeBytes": 80370018,
                "canInstall": True,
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


_VERSION = SemVer(0, 1, 12)


class _CommandRecorder(ConsoleUpdater):
    """An updater in a fixed state that records each command instead of running it."""

    def __init__(self, state: ConsoleUpdateState) -> None:
        super().__init__(SemVer(0, 1, 9), ConsolePlatform.MACOS_ARM64)
        self._state = state
        self.commands: list[tuple[str, SemVer | None]] = []

    def _record(self, command: str, version: SemVer | None = None) -> ConsoleUpdateState:
        self.commands.append((command, version))
        return self._state

    def start(self, version: SemVer) -> ConsoleUpdateState:
        return self._record("start", version)

    def cancel(self) -> ConsoleUpdateState:
        return self._record("cancel")

    def dismiss(self) -> ConsoleUpdateState:
        return self._record("dismiss")

    def restart(self) -> ConsoleUpdateState:
        return self._record("restart")


@pytest.fixture
def recorder() -> _CommandRecorder:
    updater = _CommandRecorder(ConsoleUpdatePreparing(version=_VERSION))
    install_console_updater(updater)
    return updater


_COMMAND_BODIES: dict[str, dict[str, str] | None] = {
    "start": {"version": str(_VERSION)},
    "cancel": None,
    "dismiss": None,
    "restart": None,
}
_each_command = pytest.mark.parametrize("command", _COMMAND_BODIES)


def _post_command(command: str, headers: dict[str, str]) -> httpx.Response:
    return client.post(f"/console-update/{command}", json=_COMMAND_BODIES[command], headers=headers)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (ConsoleUpdateIdle(), {"status": "idle"}),
        (
            ConsoleUpdateDownloading(version=_VERSION, received_bytes=1024, total_bytes=80370018),
            {
                "status": "downloading",
                "version": "0.1.12",
                "receivedBytes": 1024,
                "totalBytes": 80370018,
            },
        ),
        (ConsoleUpdatePreparing(version=_VERSION), {"status": "preparing", "version": "0.1.12"}),
        (ConsoleUpdateReady(version=_VERSION), {"status": "ready", "version": "0.1.12"}),
        (ConsoleUpdateRestarting(version=_VERSION), {"status": "restarting", "version": "0.1.12"}),
        *(
            (
                ConsoleUpdateFailed(
                    version=_VERSION, reason=reason, release_page_url=_RELEASE_PAGE_URL
                ),
                {
                    "status": "failed",
                    "version": "0.1.12",
                    "reason": reason.value,
                    "releasePageUrl": _RELEASE_PAGE_URL,
                },
            )
            for reason in ConsoleUpdateFailureReason
        ),
    ],
)
def test_state_response_per_state(state, expected):
    install_console_updater(_CommandRecorder(state))
    response = client.get("/console-update/state")
    assert response.status_code == 200
    assert response.json() == expected


@_each_command
@pytest.mark.parametrize("origin", [_LOOPBACK_ORIGIN, "http://localhost:8000", "http://[::1]:8000"])
def test_command_from_the_same_origin_runs_and_returns_the_state(recorder, command, origin):
    host = origin.removeprefix("http://")
    response = _post_command(command, {"Host": host, "Origin": origin})
    assert response.status_code == 200
    assert response.json() == {"status": "preparing", "version": "0.1.12"}
    assert recorder.commands == [(command, _VERSION if command == "start" else None)]


@_each_command
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing"),
        pytest.param({"Origin": "https://example.com"}, id="foreign"),
        pytest.param({"Origin": "null"}, id="null"),
        pytest.param({"Origin": "http://127.0.0.1:5173"}, id="different-port"),
        pytest.param({"Origin": "https://127.0.0.1:8000"}, id="different-scheme"),
        pytest.param({"Origin": "http://localhost:8000"}, id="different-loopback-name"),
        pytest.param(
            {"Host": "example.com:8000", "Origin": "http://example.com:8000"},
            id="non-loopback-host",
        ),
        pytest.param(
            {"Host": "127.0.0.1.example.com", "Origin": "http://127.0.0.1.example.com"},
            id="host-that-starts-like-loopback",
        ),
    ],
)
def test_command_from_another_origin_is_refused(recorder, command, headers):
    response = _post_command(command, headers)
    assert response.status_code == 403
    assert response.json() == {"detail": "This request did not come from the console's own page."}
    assert recorder.commands == []


@_each_command
@pytest.mark.parametrize(
    "form",
    [
        pytest.param({"data": {"version": "0.1.12"}}, id="urlencoded"),
        pytest.param(
            {"content": '{"version": "0.1.12"}', "headers": {"Content-Type": "text/plain"}},
            id="json-as-text",
        ),
    ],
)
def test_form_post_from_another_site_starts_nothing(recorder, command, form):
    headers = {"Origin": "https://example.com", **form.get("headers", {})}
    response = client.post(f"/console-update/{command}", **{**form, "headers": headers})
    assert response.status_code == 403
    assert recorder.commands == []


@pytest.mark.parametrize(
    "body", [{}, *({"version": version} for version in ("", "latest", "v0.1.12", "0.1", 12, None))]
)
def test_start_with_a_malformed_version_is_refused(recorder, body):
    response = client.post("/console-update/start", json=body, headers={"Origin": _LOOPBACK_ORIGIN})
    assert response.status_code == 422
    assert recorder.commands == []


def test_start_is_409_for_a_version_that_was_not_offered():
    install_console_updater(ConsoleUpdater(SemVer(0, 1, 9), ConsolePlatform.MACOS_ARM64))
    response = _post_command("start", {"Origin": _LOOPBACK_ORIGIN})
    assert response.status_code == 409
    assert client.get("/console-update/state").json() == {"status": "idle"}


_NOT_INSTALLED = {"detail": "This console does not run from an installed package."}


@pytest.mark.parametrize("path", ["check", "state"])
def test_reads_are_404_when_nothing_is_installed(path):
    response = client.get(f"/console-update/{path}")
    assert response.status_code == 404
    assert response.json() == _NOT_INSTALLED


@_each_command
def test_commands_are_404_when_nothing_is_installed(command):
    response = _post_command(command, {"Origin": _LOOPBACK_ORIGIN})
    assert response.status_code == 404
    assert response.json() == _NOT_INSTALLED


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
