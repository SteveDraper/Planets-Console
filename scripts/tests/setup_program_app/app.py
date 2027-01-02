"""Entry point of the tiny app. It reports how it was started, then runs until told to stop.

The app keeps its files in one folder under the user's temporary directory, because setup
reopens it without arguments. With ``--start`` it also starts a program, as the console
starts setup, and keeps its own exe in use for a while longer.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from server.process_host.native_windows import run_win32_loop
from server.process_host.windows_installer import (
    clear_dll_directory,
    environment_without_app,
    start_process,
)

EXCHANGE_DIRECTORY = Path(tempfile.gettempdir()) / "planets-console-setup-program-app"
STOP_FILE = EXCHANGE_DIRECTORY / "stop"
# Exit code of the started program, if the app still runs when that program ends.
EXIT_CODE_FILE = EXCHANGE_DIRECTORY / "exit-code"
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
        "path": os.environ["PATH"],
        "pyinstaller_variables": {
            name: value for name, value in os.environ.items() if name.startswith("_PYI_")
        },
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


def exit_after(seconds: float) -> None:
    time.sleep(seconds)
    os._exit(0)


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", help="Program to start and its arguments, as a JSON list.")
    parser.add_argument("--inherit", action="store_true", help="Start it without cleaning up.")
    parser.add_argument("--exit-after", type=float, help="Seconds; default: until told to stop.")
    return parser.parse_args()


def start_program(command: list[str], *, inherit: bool) -> None:
    environment = dict(os.environ)
    if not inherit:
        clear_dll_directory()
        environment = environment_without_app(environment, Path(sys.executable).parent)
    program = start_process(command, environment, EXCHANGE_DIRECTORY)
    threading.Thread(
        target=lambda: EXIT_CODE_FILE.write_text(str(program.wait()), encoding="utf-8"),
        daemon=True,
    ).start()


def main() -> None:
    arguments = parse_arguments()
    threading.Thread(target=exit_when_told, daemon=True).start()
    write_report()
    if arguments.start:
        start_program(json.loads(arguments.start), inherit=arguments.inherit)
    if arguments.exit_after is not None:
        threading.Thread(target=exit_after, args=(arguments.exit_after,), daemon=True).start()
    run_win32_loop(HostCallbacks())


if __name__ == "__main__":
    main()
