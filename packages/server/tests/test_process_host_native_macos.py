"""macOS Quit maps to uvicorn stop + run-loop return, not Cocoa terminate/exit."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest
from server.package_identity import CONSOLE_PACKAGE_DISPLAY_NAME
from server.process_host.native_macos import (
    TERMINATE_CANCEL,
    handle_macos_quit,
    handle_macos_reopen,
    macos_quit_menu_item,
    request_native_quit,
    run_work_while_appkit_runs,
    shared_dock_application,
)

# NSApplicationTerminateNow -- terminate: calls exit() if shouldTerminate returns this.
_TERMINATE_NOW = 1

# Quit is requested only once the delegate exists, so this thread's own AppKit import cannot
# change how the delegate class was defined.
_QUIT_THE_REAL_LOOP = """
import threading
import time

from server.process_host import native_macos


class Callbacks:
    def request_stop(self):
        print("stop requested", flush=True)

    def reopen_browser(self):
        pass


def quit_once_delegate_exists():
    while not native_macos._KEEP_DELEGATE:
        time.sleep(0.01)
    native_macos.request_native_quit()


threading.Thread(target=quit_once_delegate_exists, daemon=True).start()
native_macos.run_appkit_loop(Callbacks())
print("loop returned", flush=True)
"""


def test_macos_quit_cancels_cocoa_terminate_and_stops_run_loop():
    stops: list[str] = []

    reply = handle_macos_quit(
        request_stop=lambda: stops.append("uvicorn"),
        stop_run_loop=lambda: stops.append("run_loop"),
    )

    assert stops == ["uvicorn", "run_loop"]
    assert reply == TERMINATE_CANCEL
    assert reply != _TERMINATE_NOW


@pytest.mark.skipif(sys.platform != "darwin", reason="needs AppKit")
def test_quit_returns_from_the_real_appkit_loop():
    # A quit that AppKit completes itself ends the process with status 0, so only the
    # output after the loop shows that the host got control back.
    completed = subprocess.run(
        [sys.executable, "-c", _QUIT_THE_REAL_LOOP],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert completed.stdout.splitlines() == ["stop requested", "loop returned"], completed.stderr
    assert completed.returncode == 0


def test_macos_reopen_opens_browser_without_native_window():
    reopened: list[bool] = []

    creates_window = handle_macos_reopen(lambda: reopened.append(True))

    assert reopened == [True]
    assert creates_window is False


def test_macos_quit_menu_item_is_cmd_q_terminate():
    title, action, key_equivalent = macos_quit_menu_item()

    assert title == f"Quit {CONSOLE_PACKAGE_DISPLAY_NAME}"
    assert action == "terminate:"
    assert key_equivalent == "q"


def test_requested_quit_is_the_menu_quit_on_the_main_thread(monkeypatch):
    requests: list[tuple[object, ...]] = []
    application = SimpleNamespace(
        performSelectorOnMainThread_withObject_waitUntilDone_=lambda *request: requests.append(
            request
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        SimpleNamespace(NSApplication=SimpleNamespace(sharedApplication=lambda: application)),
    )

    request_native_quit()

    _, menu_action, _ = macos_quit_menu_item()
    assert requests == [(menu_action, None, False)]


def test_run_work_while_appkit_runs_does_not_open_spa():
    reopened: list[str] = []
    loop_calls: list[str] = []

    def fake_run_loop(callbacks) -> None:
        loop_calls.append("run")
        assert callbacks.reopen_browser() is None

    def fake_wait() -> None:
        return None

    def fake_stop() -> None:
        loop_calls.append("stop")

    value = run_work_while_appkit_runs(
        lambda: 17,
        run_loop=fake_run_loop,
        wait_until_running=fake_wait,
        stop_loop=fake_stop,
    )

    assert value == 17
    assert set(loop_calls) == {"run", "stop"}
    assert reopened == []


def test_run_work_while_appkit_runs_owns_appkit_on_main_before_worker():
    order: list[str] = []

    def own() -> None:
        order.append("own")

    def fake_run_loop(_callbacks) -> None:
        order.append("run")

    value = run_work_while_appkit_runs(
        lambda: 3,
        run_loop=fake_run_loop,
        wait_until_running=lambda: order.append("wait"),
        stop_loop=lambda: order.append("stop"),
        own_appkit=own,
    )

    assert value == 3
    assert order[0] == "own"


def test_app_nap_is_disabled_before_the_application_is_created(monkeypatch):
    # AppKit ignores the default once NSApplication exists.
    calls: list[object] = []
    application = SimpleNamespace(
        setActivationPolicy_=lambda policy: calls.append(("policy", policy)),
    )

    def shared_application() -> SimpleNamespace:
        calls.append("application")
        return application

    user_defaults = SimpleNamespace(
        registerDefaults_=lambda defaults: calls.append(("register", dict(defaults))),
    )
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        SimpleNamespace(
            NSApplication=SimpleNamespace(sharedApplication=shared_application),
            NSApplicationActivationPolicyRegular=0,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "Foundation",
        SimpleNamespace(NSUserDefaults=SimpleNamespace(standardUserDefaults=lambda: user_defaults)),
    )

    assert shared_dock_application() is application
    assert calls == [("register", {"NSAppSleepDisabled": True}), "application", ("policy", 0)]
