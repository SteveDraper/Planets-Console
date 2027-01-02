"""The tiny app as an installed program: where setup puts it, and how tests drive it."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import winreg
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from bundle_console_package import BUNDLE_NAME
from server.package_identity import WINDOWS_CONTENTS_DIRECTORY_PREFIX
from server.process_host.windows_installer import uninstall_key

from tests.setup_program_app.app import EXCHANGE_DIRECTORY, STOP_FILE

# The test app's own identity, so that it never touches an installed console.
APP_ID = "{5B0C7C52-0E0B-4C57-9D0C-6B7B0E2C9A11}"
DISPLAY_NAME = "Setup Program Test App"
UNINSTALL_KEY = uninstall_key(APP_ID)
EXE_NAME = f"{BUNDLE_NAME}.exe"
INSTALL_DIRECTORY = Path(os.environ["LOCALAPPDATA"]) / "Programs" / DISPLAY_NAME
INSTALLED_EXE = INSTALL_DIRECTORY / EXE_NAME
UNINSTALLER = INSTALL_DIRECTORY / "unins000.exe"
SHORTCUT = (
    Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs" / f"{DISPLAY_NAME}.lnk"
)
SETUP_TIME_LIMIT_SECONDS = 180


def wait_for[T](read: Callable[[], T | None], *, seconds: float, what: str) -> T:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = read()
        if value is not None:
            return value
        time.sleep(0.05)
    pytest.fail(f"{what} did not happen within {seconds} s")


def wait_until(is_done: Callable[[], bool], *, seconds: float, what: str) -> None:
    wait_for(lambda: True if is_done() else None, seconds=seconds, what=what)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_reports() -> list[dict]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in EXCHANGE_DIRECTORY.glob("report-*.json")
    ]


def wait_for_report(
    version: str, *, other_than_pid: int | None = None, seconds: float = 60
) -> dict:
    """The report of a running ``version``, apart from the process with ``other_than_pid``."""
    return wait_for(
        lambda: next(
            (
                report
                for report in read_reports()
                if report["version"] == version and report["pid"] != other_than_pid
            ),
            None,
        ),
        seconds=seconds,
        what=f"start of version {version}",
    )


def _is_exe_free() -> bool:
    if not INSTALLED_EXE.exists():
        return True
    try:
        with INSTALLED_EXE.open("r+b"):
            return True
    except PermissionError:
        return False


def stop_running_apps() -> None:
    """End every running copy of the installed app, and forget what it reported."""
    STOP_FILE.touch()
    wait_until(_is_exe_free, seconds=30, what="the end of the running app")
    STOP_FILE.unlink()
    for report in EXCHANGE_DIRECTORY.glob("report-*.json"):
        report.unlink()


def start_installed_app(command: list[str] | None = None, *extra: str) -> subprocess.Popen:
    """Start the app, and have it start ``command`` as the console starts setup."""
    start = ["--start", json.dumps(command)] if command else []
    return subprocess.Popen([INSTALLED_EXE, *start, *extra])


def hand_install_command(setup: Path, *, log: Path) -> list[str]:
    return [str(setup), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log}"]


def install_by_hand(setup: Path, *extra: str, log: Path) -> int:
    done = subprocess.run(
        [*hand_install_command(setup, log=log), *extra], timeout=SETUP_TIME_LIMIT_SECONDS
    )
    return done.returncode


def uninstall() -> None:
    subprocess.run([UNINSTALLER, "/VERYSILENT", "/SUPPRESSMSGBOXES"], check=True, timeout=120)
    wait_until(lambda: not UNINSTALLER.exists(), seconds=60, what="the uninstall")


def remove_every_trace() -> None:
    stop_running_apps()
    if UNINSTALLER.exists():
        uninstall()
    shutil.rmtree(INSTALL_DIRECTORY, ignore_errors=True)
    SHORTCUT.unlink(missing_ok=True)


def _what_is_left() -> list[str]:
    return [
        str(path)
        for path in (INSTALL_DIRECTORY, *INSTALL_DIRECTORY.rglob("*"), SHORTCUT)
        if path.exists()
    ]


def assert_uninstall_leaves_nothing() -> None:
    uninstall()
    deadline = time.monotonic() + 30
    while _what_is_left() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _what_is_left() == []


def program_folders() -> set[str]:
    return {path.name for path in INSTALL_DIRECTORY.glob(f"{WINDOWS_CONTENTS_DIRECTORY_PREFIX}*")}


def read_shortcut() -> tuple[str, str]:
    """The shortcut's target and icon location."""
    script = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{SHORTCUT}');"
        "$s.TargetPath; $s.IconLocation"
    )
    target, icon = _run_powershell(script).strip().splitlines()
    return target, icon


def forget_registration() -> None:
    """Leave the files as a setup killed before it registered them would."""
    for path in INSTALL_DIRECTORY.glob("unins*"):
        path.unlink()
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)


@contextmanager
def refused_registration() -> Iterator[None]:
    """Make setup fail at its last step, after the files and the shortcut."""
    change_rule = (
        f"$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('{UNINSTALL_KEY}',"
        " 'ReadWriteSubTree', 'ChangePermissions,ReadKey');"
        " $acl = $key.GetAccessControl();"
        " $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User;"
        " $rule = New-Object System.Security.AccessControl.RegistryAccessRule("
        "$user, 'SetValue,Delete', 'Deny');"
        " $acl.{change}($rule); $key.SetAccessControl($acl)"
    )
    _run_powershell(change_rule.replace("{change}", "AddAccessRule"))
    try:
        yield
    finally:
        _run_powershell(change_rule.replace("{change}", "RemoveAccessRule"))


def _run_powershell(script: str) -> str:
    return subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"$ErrorActionPreference = 'Stop'; {script}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
