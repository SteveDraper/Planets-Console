"""Support log file and native failure dialog."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from server.package_identity import CONSOLE_PACKAGE_DISPLAY_NAME

LOG_DIR_NAME = "logs"
LOG_FILE_NAME = "process-host.log"
# A dialog that nobody closes must not keep the process, and its single-instance lock, for good.
FAILURE_DIALOG_LIMIT_SECONDS = 120.0

_LOGGER = logging.getLogger("server.process_host")

# ``ProcessHostSession.stop_then``: quit, and run the given action after the server has stopped.
type StopThen = Callable[[Callable[[], None]], None]


class HostFailure(RuntimeError):
    """The process host cannot go on. Its message is for the user, in the failure dialog."""


def configure_support_logging(data_dir: Path) -> Path:
    """Log to ``{console data directory}/logs/process-host.log``. Return the path."""
    log_dir = data_dir / LOG_DIR_NAME
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / LOG_FILE_NAME
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    _LOGGER.info("Process host logging to %s", log_path)
    return log_path


def show_failure_dialog(
    message: str,
    *,
    display: Callable[[str], None] | None = None,
) -> None:
    """Tell the user in a native dialog why the process host ends. ``display`` is the test seam."""
    _LOGGER.error("Process host failure: %s", message)
    if display is not None:
        display(message)
        return
    if sys.platform == "darwin":
        _show_macos_dialog(message)
        return
    if sys.platform == "win32":
        _show_windows_dialog(message)
        return
    _LOGGER.error("No native failure dialog on this platform")


def _show_macos_dialog(message: str) -> None:
    script = (
        f"display dialog {_osascript_string(message)} "
        f"with title {_osascript_string(CONSOLE_PACKAGE_DISPLAY_NAME)} "
        'buttons {"OK"} default button "OK" with icon stop'
    )
    try:
        subprocess.run(
            ["osascript", "-e", script],
            check=False,
            capture_output=True,
            timeout=FAILURE_DIALOG_LIMIT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        _LOGGER.warning("Nobody closed the macOS failure dialog")
    except OSError:
        _LOGGER.exception("Failed to show macOS failure dialog")


def _show_windows_dialog(message: str) -> None:
    """Show the message until it is closed or the limit is over.

    A message box has no time limit of its own. One that is still open goes away with the
    process, which ends after its failure dialog.
    """
    dialog = threading.Thread(
        target=_show_message_box, args=(message,), name="failure-dialog", daemon=True
    )
    dialog.start()
    dialog.join(FAILURE_DIALOG_LIMIT_SECONDS)
    if dialog.is_alive():
        _LOGGER.warning("Nobody closed the Windows failure dialog")


def _show_message_box(message: str) -> None:
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None,
            message,
            CONSOLE_PACKAGE_DISPLAY_NAME,
            0x10,  # MB_ICONERROR
        )
    except OSError:
        _LOGGER.exception("Failed to show Windows failure dialog")


def _osascript_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
