"""How the running app starts the setup program that will replace it."""

from __future__ import annotations

import ctypes
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path


def setup_command(setup: Path, *, log: Path, relaunch: Path) -> list[str]:
    return [
        str(setup),
        "/SILENT",
        "/NOCANCEL",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/NOCLOSEAPPLICATIONS",
        f"/LOG={log}",
        f"/RELAUNCH={relaunch}",
    ]


def environment_without_app(environment: Mapping[str, str], app_directory: Path) -> dict[str, str]:
    """Drop what ties a process to this PyInstaller app, and keep the user's own settings."""

    def is_inside_app(value: str) -> bool:
        return bool(value) and Path(value).is_relative_to(app_directory)

    kept = {
        name: value
        for name, value in environment.items()
        if not name.startswith("_PYI_") and not is_inside_app(value)
    }
    for name in kept:
        if name.upper() == "PATH":
            entries = kept[name].split(os.pathsep)
            kept[name] = os.pathsep.join(each for each in entries if not is_inside_app(each))
    return kept | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}


def start_clean(
    command: list[str], *, app_directory: Path, working_directory: Path
) -> subprocess.Popen:
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    return subprocess.Popen(
        command,
        cwd=working_directory,
        env=environment_without_app(os.environ, app_directory),
    )


def start_inheriting(command: list[str], *, working_directory: Path) -> subprocess.Popen:
    return subprocess.Popen(command, cwd=working_directory)
