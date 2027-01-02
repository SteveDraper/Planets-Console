"""Look at the setup program's window from outside."""

from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass

WM_NULL = 0x0000
WM_GETTEXT = 0x000D
SMTO_ABORTIFHUNG = 0x0002


@dataclass(frozen=True)
class SetupWindow:
    answer_seconds: float | None
    texts: tuple[str, ...]
    usable_buttons: tuple[str, ...]


def read_setup_window() -> SetupWindow | None:
    """Ask setup's window for an answer and read the texts in it."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_callback, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, enum_callback, wintypes.LPARAM]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    def send(window: int, message: int, wparam: int = 0, lparam: int = 0) -> bool:
        answer = user32.SendMessageTimeoutW(
            window, message, wparam, lparam, SMTO_ABORTIFHUNG, 1000, None
        )
        return answer != 0

    found: list[int] = []

    @enum_callback
    def on_window(window, _):
        name = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(window, name, 256)
        if name.value == "TWizardForm" and user32.IsWindowVisible(window):
            found.append(window)
        return True

    user32.EnumWindows(on_window, 0)
    if not found:
        return None
    texts: list[str] = []
    usable_buttons: list[str] = []

    @enum_callback
    def on_child(window, _):
        text = ctypes.create_unicode_buffer(512)
        if send(window, WM_GETTEXT, 512, ctypes.addressof(text)) and text.value:
            texts.append(text.value)
            name = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(window, name, 256)
            is_usable = user32.IsWindowVisible(window) and user32.IsWindowEnabled(window)
            if is_usable and "Button" in name.value:
                usable_buttons.append(text.value)
        return True

    asked = time.monotonic()
    answered = send(found[0], WM_NULL)
    answer_seconds = time.monotonic() - asked if answered else None
    user32.EnumChildWindows(found[0], on_child, 0)
    return SetupWindow(answer_seconds, tuple(texts), tuple(usable_buttons))
