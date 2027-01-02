"""Windows GUI-subsystem host: unowned HWND taskbar button, Close / Alt-F4."""

from __future__ import annotations

import ctypes
import logging
from typing import Protocol

from server.package_identity import APP_USER_MODEL_ID, CONSOLE_PACKAGE_DISPLAY_NAME

_LOGGER = logging.getLogger("server.process_host.native_windows")
_KEEP_WNDPROC: list[object] = []
# The process has one host window. Set while its message loop runs.
_host_window: int | None = None

WS_OVERLAPPED = 0x00000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_EX_APPWINDOW = 0x00040000
SW_SHOWMINNOACTIVE = 7
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_SYSCOMMAND = 0x0112
SC_CLOSE = 0xF060
SC_RESTORE = 0xF120
SC_MAXIMIZE = 0xF030
CW_USEDEFAULT = 0x80000000
WM_SETICON = 0x0080
IMAGE_ICON = 1
LR_SHARED = 0x8000
# PyInstaller stores the app icon under this resource ID.
APP_ICON_RESOURCE_ID = 1
# WM_SETICON kind with the system metrics for its width and height.
_WINDOW_ICONS = (
    (0, 49, 50),  # ICON_SMALL, SM_CXSMICON, SM_CYSMICON
    (1, 11, 12),  # ICON_BIG, SM_CXICON, SM_CYICON
)


class WindowsHostCallbacks(Protocol):
    def request_stop(self) -> None: ...

    def reopen_browser(self) -> None: ...


def apply_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> None:
    """Set the process AppUserModelID before creating windows."""
    set_app_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
    set_app_id.argtypes = [ctypes.c_wchar_p]
    set_app_id.restype = ctypes.c_long
    set_app_id(app_id)


def _sys_command(wparam: int) -> int:
    return int(wparam) & 0xFFF0


def declare_win32_prototypes(
    user32: object,
    kernel32: object,
    *,
    wndclass_type: type,
    msg_type: type,
) -> None:
    """Declare ``argtypes`` / ``restype`` for every Win32 call the host makes.

    ctypes defaults to 32-bit ``int`` for arguments and return values. Handles,
    ``WPARAM`` and ``LPARAM`` are pointer-sized on x64, so undeclared calls raise
    ``OverflowError`` or truncate the value.
    """
    from ctypes import wintypes

    lresult = ctypes.c_ssize_t

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    user32.RegisterClassW.argtypes = [ctypes.POINTER(wndclass_type)]
    user32.RegisterClassW.restype = wintypes.ATOM

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = lresult

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.GetMessageW.argtypes = [
        ctypes.POINTER(msg_type),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(msg_type)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(msg_type)]
    user32.DispatchMessageW.restype = lresult

    user32.SetProcessDPIAware.argtypes = []
    user32.SetProcessDPIAware.restype = wintypes.BOOL

    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    # The name slot takes a resource ID here, not a string pointer.
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE

    user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.SendMessageW.restype = lresult

    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL


def set_window_icons(user32: object, hwnd: int, instance: int) -> None:
    """Show the executable's icon on the taskbar and in Alt-Tab."""
    for kind, width_metric, height_metric in _WINDOW_ICONS:
        icon = user32.LoadImageW(
            instance,
            APP_ICON_RESOURCE_ID,
            IMAGE_ICON,
            user32.GetSystemMetrics(width_metric),
            user32.GetSystemMetrics(height_metric),
            LR_SHARED,
        )
        if not icon:
            _LOGGER.warning("The executable has no icon resource for the taskbar window")
            return
        user32.SendMessageW(hwnd, WM_SETICON, kind, icon)


def request_native_quit() -> None:
    """Close the host window as the user does. Callable from any thread; returns without waiting."""
    if _host_window is None:
        raise RuntimeError("The process host has no window to close")
    if not ctypes.windll.user32.PostMessageW(_host_window, WM_CLOSE, 0, 0):
        raise ctypes.WinError()


def run_win32_loop(callbacks: WindowsHostCallbacks) -> None:
    """Block on a hidden/minimized unowned HWND until Close / Alt-F4."""
    from ctypes import wintypes

    global _host_window
    apply_app_user_model_id()
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    lresult = ctypes.c_ssize_t
    wndproc_type = ctypes.WINFUNCTYPE(
        lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", wndproc_type),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", wintypes.POINT),
        ]

    class_name = "PlanetsConsoleProcessHost"
    declare_win32_prototypes(user32, kernel32, wndclass_type=WNDCLASSW, msg_type=MSG)
    # Without this, Windows reports icon sizes for 100% scaling and stretches the icon.
    user32.SetProcessDPIAware()
    wndproc = wndproc_type(_make_wnd_proc(callbacks, user32))
    wc = WNDCLASSW()
    wc.lpfnWndProc = wndproc
    wc.hInstance = kernel32.GetModuleHandleW(None)
    wc.lpszClassName = class_name
    atom = user32.RegisterClassW(ctypes.byref(wc))
    if not atom:
        raise ctypes.WinError()
    hwnd = user32.CreateWindowExW(
        WS_EX_APPWINDOW,
        class_name,
        CONSOLE_PACKAGE_DISPLAY_NAME,
        WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
        CW_USEDEFAULT,
        CW_USEDEFAULT,
        1,
        1,
        None,
        None,
        wc.hInstance,
        None,
    )
    if not hwnd:
        raise ctypes.WinError()
    set_window_icons(user32, hwnd, wc.hInstance)
    user32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)
    # WNDPROC must remain referenced for the lifetime of the window.
    _KEEP_WNDPROC.append(wndproc)
    _LOGGER.info("Starting Win32 message loop")
    msg = MSG()
    _host_window = hwnd
    try:
        while True:
            result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if result == 0:
                break
            if result == -1:
                raise ctypes.WinError()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        _host_window = None


def _make_wnd_proc(callbacks: WindowsHostCallbacks, user32: object):
    def wnd_proc(hwnd: int, message: int, wparam: int, lparam: int) -> int:
        if message == WM_SYSCOMMAND:
            command = _sys_command(wparam)
            if command in (SC_RESTORE, SC_MAXIMIZE):
                callbacks.reopen_browser()
                user32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)
                return 0
            if command == SC_CLOSE:
                callbacks.request_stop()
                user32.DestroyWindow(hwnd)
                return 0
        if message == WM_CLOSE:
            callbacks.request_stop()
            user32.DestroyWindow(hwnd)
            return 0
        if message == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    return wnd_proc
