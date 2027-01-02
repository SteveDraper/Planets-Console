"""Console updater: every state change, and what each attempt leaves behind.

The attempt runs on its real thread. Tests hold it at gates in the fake installer and in
GitHub's reply, and join it, so nothing here waits for a time to pass.
"""

from __future__ import annotations

import errno
import gc
import hashlib
import logging
import threading
import weakref
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx
import pytest
from api.console_installer import ConsoleInstallError
from api.console_release import ConsolePlatform, SemVer, installer_asset_name
from api.exceptions import ConflictError
from api.github_releases import release_asset_url
from api.models.console_update import (
    ConsoleUpdateAvailable,
    ConsoleUpdateDownloading,
    ConsoleUpdateFailed,
    ConsoleUpdateFailureReason,
    ConsoleUpdateIdle,
    ConsoleUpdatePreparing,
    ConsoleUpdateReady,
    ConsoleUpdateRestarting,
    ConsoleUpdateState,
    ConsoleUpdateUnavailable,
    ConsoleUpToDate,
)
from api.services.console_updater import ConsoleUpdater

from tests.console_installer_fakes import FakeConsoleInstaller, FakePreparedConsoleUpdate
from tests.worker_gate import WorkerGate

_INSTALLED = SemVer(0, 1, 9)
_NEWER = SemVer(0, 1, 12)
_NEWEST = SemVer(0, 1, 13)
_PLATFORM = ConsolePlatform.MACOS_ARM64
_CONTENT = b"installer content"
_FIRST_CHUNK = _CONTENT[:9]
_WAIT_SECONDS = 30.0
"""Only a broken test waits this long."""


def _failed(reason: ConsoleUpdateFailureReason) -> ConsoleUpdateFailed:
    return ConsoleUpdateFailed(
        version=_NEWER,
        reason=reason,
        release_page_url="https://github.com/SteveDraper/Planets-Console/releases/tag/v0.1.12",
    )


@dataclass
class PublishedRelease:
    """GitHub's replies for one release with an installer for the test platform."""

    version: SemVer = _NEWER
    size: int = len(_CONTENT)
    sha256: str = field(default_factory=lambda: hashlib.sha256(_CONTENT).hexdigest())
    body: Callable[[], Iterator[bytes]] = lambda: iter([_CONTENT])

    def reply(self, request: httpx.Request) -> httpx.Response:
        name = installer_asset_name(self.version, _PLATFORM)
        if str(request.url) == release_asset_url(self.version, name):
            return httpx.Response(200, content=self.body())
        asset = {"name": name, "size": self.size, "digest": f"sha256:{self.sha256}"}
        return httpx.Response(
            200,
            json={
                "tag_name": f"v{self.version}",
                "published_at": "2026-12-30T00:40:23Z",
                "assets": [asset],
            },
        )


class UpdateBench:
    """An updater with a fake installer and GitHub, and control over its attempt threads."""

    def __init__(self, installer: FakeConsoleInstaller) -> None:
        self.installer = installer
        self.release = PublishedRelease()
        self.updater = ConsoleUpdater(_INSTALLED, _PLATFORM, installer)
        self.requests: list[httpx.Request] = []
        self.gates: list[WorkerGate] = []

    def gate(self) -> WorkerGate:
        gate = WorkerGate(hold_seconds=_WAIT_SECONDS)
        self.gates.append(gate)
        return gate

    def hold_download(self) -> WorkerGate:
        """Hold the next download after its first chunk."""
        gate = self.gate()

        def body() -> Iterator[bytes]:
            yield _FIRST_CHUNK
            gate.hold()
            yield _CONTENT[len(_FIRST_CHUNK) :]

        self.release.body = body
        return gate

    def hold_prepare(self) -> WorkerGate:
        self.installer.prepare_step.gate = self.gate()
        return self.installer.prepare_step.gate

    def check_and_start(self) -> ConsoleUpdateState:
        self.updater.check()
        return self.updater.start(self.release.version)

    def download_count(self) -> int:
        return sum(request.url.host == "github.com" for request in self.requests)

    def finish(self) -> None:
        """Release every gate and wait for every attempt thread to end."""
        for gate in self.gates:
            gate.release.set()
        join_attempts(attempt_threads())


def attempt_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "console-update"]


def join_attempts(threads: list[threading.Thread]) -> None:
    for thread in threads:
        thread.join(timeout=_WAIT_SECONDS)
        assert not thread.is_alive()


def wait_until_held(gate: WorkerGate) -> None:
    assert gate.held.wait(timeout=_WAIT_SECONDS)


@pytest.fixture
def bench(github, tmp_path):
    bench = UpdateBench(FakeConsoleInstaller(tmp_path))
    bench.requests = github(lambda request: bench.release.reply(request))
    yield bench
    bench.finish()


_DOWNLOADING = ConsoleUpdateDownloading(
    version=_NEWER, received_bytes=len(_FIRST_CHUNK), total_bytes=len(_CONTENT)
)


def _reach_idle(bench: UpdateBench) -> None:
    bench.updater.check()


def _reach_downloading(bench: UpdateBench) -> None:
    gate = bench.hold_download()
    bench.check_and_start()
    wait_until_held(gate)


def _reach_preparing(bench: UpdateBench) -> None:
    gate = bench.hold_prepare()
    bench.check_and_start()
    wait_until_held(gate)


def _reach_ready(bench: UpdateBench) -> None:
    bench.check_and_start()
    bench.finish()


def _reach_restarting(bench: UpdateBench) -> None:
    _reach_ready(bench)
    bench.updater.restart()


def _reach_failed(bench: UpdateBench) -> None:
    bench.installer.open_step.error = ConsoleInstallError(
        ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE, "The folder is read-only."
    )
    bench.check_and_start()
    bench.finish()
    bench.installer.open_step.error = None


_REACH = {
    ConsoleUpdateIdle(): _reach_idle,
    _DOWNLOADING: _reach_downloading,
    ConsoleUpdatePreparing(version=_NEWER): _reach_preparing,
    ConsoleUpdateReady(version=_NEWER): _reach_ready,
    ConsoleUpdateRestarting(version=_NEWER): _reach_restarting,
    _failed(ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE): _reach_failed,
}
_COMMANDS: dict[str, Callable[[ConsoleUpdater], ConsoleUpdateState]] = {
    "start": lambda updater: updater.start(_NEWER),
    "cancel": ConsoleUpdater.cancel,
    "dismiss": ConsoleUpdater.dismiss,
    "restart": ConsoleUpdater.restart,
}
_CHANGES: dict[tuple[type, str], ConsoleUpdateState] = {
    (ConsoleUpdateIdle, "start"): ConsoleUpdateDownloading(
        version=_NEWER, received_bytes=0, total_bytes=len(_CONTENT)
    ),
    (ConsoleUpdateDownloading, "cancel"): ConsoleUpdateIdle(),
    (ConsoleUpdatePreparing, "cancel"): ConsoleUpdateIdle(),
    (ConsoleUpdateReady, "restart"): ConsoleUpdateRestarting(version=_NEWER),
    (ConsoleUpdateFailed, "dismiss"): ConsoleUpdateIdle(),
}
"""The state each command leads to. Every other pair leaves the state as it was."""


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize("state", _REACH, ids=lambda state: type(state).__name__)
def test_each_command_in_each_state(bench, state, command):
    _REACH[state](bench)
    assert bench.updater.state == state
    # A new attempt stays at its first step, so that its first state can be read.
    bench.installer.open_step.gate = bench.gate()

    expected = _CHANGES.get((type(state), command), state)
    assert _COMMANDS[command](bench.updater) == expected
    assert bench.updater.state == expected


def test_a_started_update_gives_the_installer_the_checked_file(bench):
    _reach_ready(bench)
    assert bench.installer.prepared_files == [
        ("Planets-Console-0.1.12-macos-arm64.dmg", _CONTENT, _NEWER)
    ]
    assert len(bench.installer.earlier_updates().workspaces) == 1


def test_two_simultaneous_starts_make_one_download(bench):
    gate = bench.hold_download()
    bench.updater.check()
    both_ready = threading.Barrier(2, timeout=_WAIT_SECONDS)

    def start() -> ConsoleUpdateState:
        both_ready.wait()
        return bench.updater.start(_NEWER)

    with ThreadPoolExecutor(2) as pool:
        starts = [pool.submit(start) for _ in range(2)]
    for started in starts:
        assert isinstance(started.result(), ConsoleUpdateDownloading)
    wait_until_held(gate)
    bench.finish()

    assert bench.updater.state == ConsoleUpdateReady(version=_NEWER)
    assert bench.download_count() == 1
    assert bench.installer.open_step.call_count == 1


def test_a_start_with_an_older_offer_joins_the_running_update(bench):
    _reach_downloading(bench)
    assert bench.updater.start(SemVer(0, 1, 11)) == _DOWNLOADING


def test_an_idle_updater_refuses_a_version_other_than_the_last_offer(bench):
    with pytest.raises(ConflictError):
        bench.updater.start(_NEWER)

    bench.updater.check()
    bench.release = PublishedRelease(version=_NEWEST)
    bench.updater.check()
    with pytest.raises(ConflictError):
        bench.updater.start(_NEWER)

    assert bench.updater.state == ConsoleUpdateIdle()
    assert attempt_threads() == []


def test_a_check_that_finds_nothing_to_install_withdraws_the_offer(bench):
    bench.updater.check()
    bench.release = PublishedRelease(version=_INSTALLED)
    assert isinstance(bench.updater.check(), ConsoleUpToDate)
    with pytest.raises(ConflictError):
        bench.updater.start(_NEWER)


def test_an_offer_without_a_usable_digest_cannot_be_started(bench):
    bench.release.sha256 = "unusable"
    check = bench.updater.check()
    assert isinstance(check, ConsoleUpdateAvailable)
    with pytest.raises(ConflictError):
        bench.updater.start(_NEWER)


def test_a_failed_check_keeps_the_offer(bench, monkeypatch):
    bench.updater.check()
    with monkeypatch.context() as offline:
        offline.setattr(PublishedRelease, "reply", lambda *_args: httpx.Response(503))
        assert bench.updater.check() == ConsoleUpdateUnavailable()
    assert isinstance(bench.updater.start(_NEWER), ConsoleUpdateDownloading)


def test_a_start_whose_thread_cannot_run_changes_nothing(bench, monkeypatch):
    def refuse_to_start(_thread) -> None:
        raise RuntimeError("can't start new thread")

    bench.updater.check()
    with monkeypatch.context() as no_threads:
        no_threads.setattr(threading.Thread, "start", refuse_to_start)
        with pytest.raises(RuntimeError):
            bench.updater.start(_NEWER)
    assert bench.updater.state == ConsoleUpdateIdle()
    assert isinstance(bench.updater.start(_NEWER), ConsoleUpdateDownloading)


def test_cancel_before_the_workspace_is_open_downloads_nothing(bench):
    gate = bench.gate()
    bench.installer.open_step.gate = gate
    bench.check_and_start()
    wait_until_held(gate)
    bench.updater.cancel()
    bench.finish()

    assert bench.updater.state == ConsoleUpdateIdle()
    assert bench.installer.earlier_updates().workspaces == ()
    assert bench.download_count() == 0


@pytest.mark.parametrize("reach", [_reach_downloading, _reach_preparing])
def test_a_cancelled_attempt_removes_its_workspace_and_publishes_nothing(bench, reach):
    reach(bench)
    assert len(bench.installer.earlier_updates().workspaces) == 1
    bench.updater.cancel()
    bench.finish()

    assert bench.updater.state == ConsoleUpdateIdle()
    assert bench.installer.earlier_updates().workspaces == ()


def test_a_cancelled_attempt_that_then_fails_publishes_nothing(bench):
    bench.installer.prepare_step.error = ConsoleInstallError(
        ConsoleUpdateFailureReason.INSTALLER_INVALID, "Wrong signature."
    )
    _reach_preparing(bench)
    bench.updater.cancel()
    bench.finish()

    assert bench.updater.state == ConsoleUpdateIdle()
    assert bench.installer.earlier_updates().workspaces == ()


@pytest.mark.parametrize("reach", [_reach_downloading, _reach_preparing])
def test_a_cancelled_attempt_leaves_a_newer_one_alone(bench, reach):
    reach(bench)
    cancelled_threads = attempt_threads()
    [cancelled_workspace] = bench.installer.earlier_updates().workspaces
    cancelled_gates = list(bench.gates)
    bench.updater.cancel()

    bench.installer.prepare_step.gate = None
    _reach_downloading(bench)
    for gate in cancelled_gates:
        gate.release.set()
    join_attempts(cancelled_threads)

    assert bench.updater.state == _DOWNLOADING
    [workspace] = bench.installer.earlier_updates().workspaces
    assert workspace != cancelled_workspace
    bench.finish()
    assert bench.updater.state == ConsoleUpdateReady(version=_NEWER)
    assert bench.installer.earlier_updates().workspaces == (workspace,)


def _dropped_body() -> Iterator[bytes]:
    yield _FIRST_CHUNK
    raise httpx.ReadError("connection reset", request=httpx.Request("GET", "https://example.com"))


def _change_release(**fields: object) -> Callable[[UpdateBench], None]:
    def change(bench: UpdateBench) -> None:
        for name, value in fields.items():
            setattr(bench.release, name, value)

    return change


def _fail_prepare(error: Exception) -> Callable[[UpdateBench], None]:
    def change(bench: UpdateBench) -> None:
        bench.installer.prepare_step.error = error

    return change


@pytest.mark.parametrize(
    ("break_update", "reason"),
    [
        (_change_release(size=len(_CONTENT) - 1), ConsoleUpdateFailureReason.DOWNLOAD_CORRUPT),
        (_change_release(size=len(_CONTENT) + 1), ConsoleUpdateFailureReason.DOWNLOAD_CORRUPT),
        (_change_release(sha256="0a" * 32), ConsoleUpdateFailureReason.DOWNLOAD_CORRUPT),
        (_change_release(body=_dropped_body), ConsoleUpdateFailureReason.DOWNLOAD_FAILED),
        (
            _fail_prepare(
                ConsoleInstallError(
                    ConsoleUpdateFailureReason.INSTALLER_INVALID, "Wrong signature."
                )
            ),
            ConsoleUpdateFailureReason.INSTALLER_INVALID,
        ),
        (
            _fail_prepare(OSError(errno.ENOSPC, "No space left on device")),
            ConsoleUpdateFailureReason.DISK_FULL,
        ),
        (
            _fail_prepare(OSError(errno.EIO, "Input/output error")),
            ConsoleUpdateFailureReason.UNEXPECTED,
        ),
        (_fail_prepare(KeyError("bug")), ConsoleUpdateFailureReason.UNEXPECTED),
    ],
)
def test_a_failed_attempt_says_why_and_removes_its_workspace(bench, break_update, reason):
    break_update(bench)
    bench.check_and_start()
    bench.finish()
    assert bench.updater.state == _failed(reason)
    assert bench.installer.earlier_updates().workspaces == ()


def test_a_disk_that_fills_during_the_download_is_reported(bench, monkeypatch):
    def write_to_full_disk(*_args, **_kwargs) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("api.services.console_updater.download_release_asset", write_to_full_disk)
    bench.check_and_start()
    bench.finish()
    assert bench.updater.state == _failed(ConsoleUpdateFailureReason.DISK_FULL)
    assert bench.installer.earlier_updates().workspaces == ()


def test_an_unexpected_failure_is_logged_with_its_traceback(bench, caplog):
    bench.installer.prepare_step.error = KeyError("bug")
    with caplog.at_level(logging.WARNING, logger="api.services.console_updater"):
        bench.check_and_start()
        bench.finish()
    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None


def test_a_workspace_that_cannot_be_removed_does_not_hide_the_failure(bench, caplog):
    bench.installer.prepare_step.error = ConsoleInstallError(
        ConsoleUpdateFailureReason.INSTALLER_INVALID, "Wrong signature."
    )
    bench.installer.discard_step.error = PermissionError("in use")
    bench.check_and_start()
    bench.finish()
    assert bench.updater.state == _failed(ConsoleUpdateFailureReason.INSTALLER_INVALID)
    assert "in use" in caplog.text


def test_an_update_can_be_tried_again_after_a_failure(bench):
    _reach_failed(bench)
    bench.updater.dismiss()
    _reach_ready(bench)
    assert bench.updater.state == ConsoleUpdateReady(version=_NEWER)


def test_restarting_is_shown_only_once_the_restart_has_begun(bench):
    _reach_ready(bench)
    gate = bench.gate()
    bench.installer.restart_step.gate = gate
    with ThreadPoolExecutor(1) as pool:
        restart = pool.submit(bench.updater.restart)
        wait_until_held(gate)
        ready = ConsoleUpdateReady(version=_NEWER)
        for command in _COMMANDS.values():
            assert command(bench.updater) == ready
        gate.release.set()
    assert restart.result() == ConsoleUpdateRestarting(version=_NEWER)
    assert bench.installer.restart_step.call_count == 1
    assert len(bench.installer.earlier_updates().workspaces) == 1


def test_a_restart_that_cannot_begin_fails_and_removes_the_workspace(bench):
    _reach_ready(bench)
    bench.installer.restart_step.error = RuntimeError("already stopping")
    failed = _failed(ConsoleUpdateFailureReason.RESTART_FAILED)
    assert bench.updater.restart() == failed
    assert bench.updater.state == failed
    assert bench.installer.earlier_updates().workspaces == ()

    bench.installer.restart_step.error = None
    bench.updater.dismiss()
    _reach_restarting(bench)
    assert bench.updater.state == ConsoleUpdateRestarting(version=_NEWER)


def test_the_prepared_update_is_kept_while_restarting(bench, monkeypatch):
    """It may own what the relaunch waits on, which must last until the process exits."""
    prepared: list[weakref.ref[FakePreparedConsoleUpdate]] = []
    prepare = FakeConsoleInstaller.prepare

    def record_prepared(*args) -> FakePreparedConsoleUpdate:
        update = prepare(*args)
        prepared.append(weakref.ref(update))
        return update

    monkeypatch.setattr(FakeConsoleInstaller, "prepare", record_prepared)
    _reach_restarting(bench)
    gc.collect()
    [kept] = prepared
    assert kept() is not None


def test_an_install_that_failed_earlier_is_shown_until_it_is_dismissed():
    updater = ConsoleUpdater(_INSTALLED, _PLATFORM, failed_version=_NEWER)

    assert updater.state == _failed(ConsoleUpdateFailureReason.INSTALL_FAILED)
    assert updater.dismiss() == ConsoleUpdateIdle()
