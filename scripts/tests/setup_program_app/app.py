"""Entry point of the tiny app. It reports how it was started, then runs until told to stop.

The app keeps its files in one folder under the user's temporary directory, because setup
reopens it without arguments.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from server.process_host.native_windows import run_win32_loop

EXCHANGE_DIRECTORY = Path(tempfile.gettempdir()) / "planets-console-setup-program-app"
STOP_FILE = EXCHANGE_DIRECTORY / "stop"
VERSION_FILE_NAME = "version.txt"
STOP_POLL_SECONDS = 0.05


def dll_directory() -> str:
    buffer = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetDllDirectoryW(len(buffer), buffer)
    return buffer.value


def write_report() -> None:
    contents_directory = Path(sys._MEIPASS)
    report = {
        "pid": os.getpid(),
        "version": (contents_directory / VERSION_FILE_NAME).read_text(encoding="utf-8").strip(),
        "executable": sys.executable,
        "contents_directory": str(contents_directory),
        "arguments": sys.argv[1:],
        "working_directory": os.getcwd(),
        "dll_directory": dll_directory(),
        "environment": dict(os.environ),
    }
    EXCHANGE_DIRECTORY.mkdir(exist_ok=True)
    path = EXCHANGE_DIRECTORY / f"report-{os.getpid()}.json"
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(report, indent=2), encoding="utf-8")
    partial.replace(path)


def exit_when_told() -> None:
    while not STOP_FILE.exists():
        time.sleep(STOP_POLL_SECONDS)
    os._exit(0)


class HostCallbacks:
    def request_stop(self) -> None:
        pass

    def reopen_browser(self) -> None:
        pass


def main() -> None:
    threading.Thread(target=exit_when_told, daemon=True).start()
    write_report()
    run_win32_loop(HostCallbacks())


if __name__ == "__main__":
    main()
