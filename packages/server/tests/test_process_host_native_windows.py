"""Win32 prototype declarations for the Windows process host message loop."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from types import SimpleNamespace

import pytest
from server.process_host import native_windows
from server.process_host.native_windows import (
    CW_USEDEFAULT,
    WM_CLOSE,
    WM_SETICON,
    declare_win32_prototypes,
    request_native_quit,
    run_win32_loop,
    set_window_icons,
)
from server.process_host.support import show_failure_dialog

POINTER_SIZE = ctypes.sizeof(ctypes.c_void_p)


class _FakeDll:
    """Records ``argtypes`` / ``restype`` assigned to each looked-up function."""

    def __init__(self) -> None:
        self._functions: dict[str, SimpleNamespace] = {}

    def __getattr__(self, name: str) -> SimpleNamespace:
        return self._functions.setdefault(name, SimpleNamespace())


class _WindowClass(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT)]


class _Message(ctypes.Structure):
    _fields_ = [("message", wintypes.UINT)]


@pytest.fixture
def declared() -> tuple[_FakeDll, _FakeDll]:
    user32 = _FakeDll()
    kernel32 = _FakeDll()
    declare_win32_prototypes(user32, kernel32, wndclass_type=_WindowClass, msg_type=_Message)
    return user32, kernel32


def test_every_call_declares_argtypes_and_restype(declared):
    user32, kernel32 = declared
    expected_user32 = {
        "RegisterClassW",
        "CreateWindowExW",
        "ShowWindow",
        "DestroyWindow",
        "DefWindowProcW",
        "PostQuitMessage",
        "GetMessageW",
        "TranslateMessage",
        "DispatchMessageW",
        "SetProcessDPIAware",
        "GetSystemMetrics",
        "LoadImageW",
        "SendMessageW",
        "PostMessageW",
    }
    assert set(user32._functions) == expected_user32
    assert set(kernel32._functions) == {"GetModuleHandleW"}
    for dll in (user32, kernel32):
        for function in dll._functions.values():
            assert hasattr(function, "argtypes")
            assert hasattr(function, "restype")


def test_handles_are_declared_pointer_sized(declared):
    user32, kernel32 = declared

    create_window = user32.CreateWindowExW
    assert len(create_window.argtypes) == 12
    window_handle_slots = (8, 9, 10, 11)  # parent, menu, hInstance, lpParam
    for slot in window_handle_slots:
        assert ctypes.sizeof(create_window.argtypes[slot]) == POINTER_SIZE
    assert ctypes.sizeof(create_window.restype) == POINTER_SIZE
    assert ctypes.sizeof(kernel32.GetModuleHandleW.restype) == POINTER_SIZE
    assert ctypes.sizeof(user32.LoadImageW.restype) == POINTER_SIZE
    icon_handle_slot = 3  # lParam
    assert ctypes.sizeof(user32.SendMessageW.argtypes[icon_handle_slot]) == POINTER_SIZE


def test_default_window_proc_accepts_pointer_sized_wparam_and_lparam(declared):
    user32, _ = declared

    default_proc = user32.DefWindowProcW
    hwnd, message, wparam, lparam = default_proc.argtypes
    assert ctypes.sizeof(hwnd) == POINTER_SIZE
    assert ctypes.sizeof(message) == ctypes.sizeof(ctypes.c_uint)
    assert ctypes.sizeof(wparam) == POINTER_SIZE
    assert ctypes.sizeof(lparam) == POINTER_SIZE
    assert ctypes.sizeof(default_proc.restype) == POINTER_SIZE
    assert ctypes.sizeof(user32.DispatchMessageW.restype) == POINTER_SIZE


def test_create_window_accepts_use_default_coordinates(declared):
    user32, _ = declared
    position_slot_x, position_slot_y = 4, 5
    for slot in (position_slot_x, position_slot_y):
        argtype = user32.CreateWindowExW.argtypes[slot]
        assert argtype(CW_USEDEFAULT).value == -(2**31)


class _IconUser32:
    """Serves one icon handle per requested size and records the icons a window is given."""

    SYSTEM_METRICS = {49: 32, 50: 32, 11: 64, 12: 64}

    def __init__(self, *, has_icon: bool) -> None:
        self._has_icon = has_icon
        self.window_icons: dict[int, int] = {}

    def GetSystemMetrics(self, metric: int) -> int:
        return self.SYSTEM_METRICS[metric]

    def LoadImageW(self, _instance, _name, _kind, width, height, _flags) -> int | None:
        assert width == height
        return 1000 + width if self._has_icon else None

    def SendMessageW(self, _hwnd, message, icon_kind, icon) -> int:
        assert message == WM_SETICON
        self.window_icons[icon_kind] = icon
        return 0


def test_window_gets_a_small_and_a_big_icon_at_the_system_sizes():
    user32 = _IconUser32(has_icon=True)
    set_window_icons(user32, hwnd=1, instance=2)
    icon_small, icon_big = 0, 1
    assert user32.window_icons == {icon_small: 1032, icon_big: 1064}


def test_missing_icon_resource_is_logged_and_does_not_stop_the_host(caplog):
    user32 = _IconUser32(has_icon=False)
    set_window_icons(user32, hwnd=1, instance=2)
    assert user32.window_icons == {}
    assert "no icon resource" in caplog.text


class TestRequestedQuit:
    @pytest.fixture
    def posted(self, monkeypatch) -> list[tuple[int, int, int, int]]:
        messages: list[tuple[int, int, int, int]] = []

        def post_message(*message: int) -> int:
            messages.append(message)
            return 1

        monkeypatch.setattr(
            ctypes,
            "windll",
            SimpleNamespace(user32=SimpleNamespace(PostMessageW=post_message)),
            raising=False,
        )
        return messages

    def test_closes_the_host_window(self, posted, monkeypatch):
        monkeypatch.setattr(native_windows, "_host_window", 42)
        request_native_quit()
        assert posted == [(42, WM_CLOSE, 0, 0)]

    def test_is_refused_without_a_window(self, posted):
        with pytest.raises(RuntimeError, match="no window"):
            request_native_quit()
        assert posted == []


@pytest.mark.skipif(sys.platform != "win32", reason="needs a Windows message loop")
def test_requested_quit_ends_the_real_loop():
    stops: list[str] = []

    def quit_once_the_window_is_up() -> None:
        deadline = time.monotonic() + 10
        while native_windows._host_window is None and time.monotonic() < deadline:
            time.sleep(0.01)
        request_native_quit()

    requester = threading.Thread(target=quit_once_the_window_is_up)
    requester.start()
    run_win32_loop(
        SimpleNamespace(request_stop=lambda: stops.append("stop"), reopen_browser=lambda: None)
    )
    requester.join()
    assert stops == ["stop"]
    assert native_windows._host_window is None


@pytest.mark.skipif(sys.platform != "win32", reason="needs a real Windows message box")
def test_a_real_windows_dialog_that_nobody_closes_returns_after_the_limit(monkeypatch, caplog):
    monkeypatch.setattr("server.process_host.support.FAILURE_DIALOG_LIMIT_SECONDS", 2.0)
    started = time.monotonic()
    show_failure_dialog("Shown by a test. It closes when the test run ends.")
    assert time.monotonic() - started >= 2.0
    assert "Nobody closed" in caplog.text
