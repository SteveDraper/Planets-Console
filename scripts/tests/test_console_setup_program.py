"""Installing a console version on Windows, run for real against a tiny packaged app."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from api.console_release import parse_semver
from bundle_console_package import BUNDLE_NAME
from console_icon import require_console_icon
from server.package_identity import windows_contents_directory
from wrap_console_package import find_iscc, iscc_compile_args, iss_path

from tests.setup_program_app.app import EXCHANGE_DIRECTORY, EXIT_CODE_FILE, STOP_FILE
from tests.setup_program_app.build import REPO_ROOT, build_app
from tests.setup_program_app.setup_launch import setup_command

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="runs Windows programs")

OLD_VERSION = "0.0.1"
NEW_VERSION = "0.0.2"
EXE_NAME = f"{BUNDLE_NAME}.exe"
REPLACE_REPETITIONS = 10

# The test app's own identity, so that it never touches an installed console.
TEST_APP_ID = "{5B0C7C52-0E0B-4C57-9D0C-6B7B0E2C9A11}"
TEST_DISPLAY_NAME = "Setup Program Test App"
LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", ""))
ROAMING_APP_DATA = Path(os.environ.get("APPDATA", ""))
INSTALL_DIRECTORY = LOCAL_APP_DATA / "Programs" / TEST_DISPLAY_NAME
INSTALLED_EXE = INSTALL_DIRECTORY / EXE_NAME
SHORTCUT = ROAMING_APP_DATA / "Microsoft/Windows/Start Menu/Programs" / f"{TEST_DISPLAY_NAME}.lnk"

SETUP_TIME_LIMIT_SECONDS = 180
SLOW_EXIT_SECONDS = 20
# UpdateWaitSeconds in console_package.iss.
UPDATE_WAIT_SECONDS = 60
SLOWEST_WINDOW_ANSWER_SECONDS = 0.25
# ExitCodeExeNotReplaced in console_package.iss.
EXIT_CODE_EXE_NOT_REPLACED = 100
WM_NULL = 0x0000
WM_GETTEXT = 0x000D
SMTO_ABORTIFHUNG = 0x0002


def wait_for[T](read: Callable[[], T | None], *, seconds: float, what: str) -> T:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = read()
        if value is not None:
            return value
        time.sleep(0.05)
    pytest.fail(f"{what} did not happen within {seconds} s")


def read_reports() -> list[dict]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in EXCHANGE_DIRECTORY.glob("report-*.json")
    ]


def wait_for_report(version: str, *, seconds: float = 60) -> dict:
    return wait_for(
        lambda: next((each for each in read_reports() if each["version"] == version), None),
        seconds=seconds,
        what=f"start of version {version}",
    )


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="session")
def packaged_apps(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("packaged apps")
    return {
        version: build_app(
            root / version,
            version=version,
            contents_directory=windows_contents_directory(version),
        )
        for version in (OLD_VERSION, NEW_VERSION)
    }


@pytest.fixture
def exchange_directory() -> Iterator[Path]:
    shutil.rmtree(EXCHANGE_DIRECTORY, ignore_errors=True)
    EXCHANGE_DIRECTORY.mkdir()
    yield EXCHANGE_DIRECTORY
    STOP_FILE.touch()


def test_running_exe_cannot_be_replaced_until_it_exits(packaged_apps, exchange_directory, tmp_path):
    """``Path.replace`` calls ``MoveFileExW`` with ``MOVEFILE_REPLACE_EXISTING``."""
    release_times = []
    for repetition in range(REPLACE_REPETITIONS):
        for path in exchange_directory.iterdir():
            path.unlink()
        installed = tmp_path / f"installed app {repetition}"
        shutil.copytree(packaged_apps[OLD_VERSION], installed)
        new_contents = windows_contents_directory(NEW_VERSION)
        shutil.copytree(packaged_apps[NEW_VERSION] / new_contents, installed / new_contents)
        exe = installed / EXE_NAME
        new_exe = installed / f"{EXE_NAME}.new"
        shutil.copy2(packaged_apps[NEW_VERSION] / EXE_NAME, new_exe)
        old_digest, new_digest = digest(exe), digest(new_exe)
        assert old_digest != new_digest

        running = subprocess.Popen([exe])
        wait_for_report(OLD_VERSION)
        for _ in range(20):
            with pytest.raises(PermissionError) as refused:
                new_exe.replace(exe)
            assert digest(exe) == old_digest
            assert digest(new_exe) == new_digest
            time.sleep(0.05)
        assert running.poll() is None

        STOP_FILE.touch()
        running.wait(timeout=30)
        exited = time.monotonic()

        def replace_exe(source: Path = new_exe, target: Path = exe) -> bool | None:
            try:
                source.replace(target)
            except PermissionError:
                return None
            return True

        wait_for(replace_exe, seconds=60, what="replacement after the exit")
        release_times.append(time.monotonic() - exited)
        assert digest(exe) == new_digest
        print(f"refused with Windows error {refused.value.winerror}")

        STOP_FILE.unlink()
        updated = subprocess.Popen([exe])
        report = wait_for_report(NEW_VERSION)
        assert Path(report["contents_directory"]).name == new_contents
        STOP_FILE.touch()
        updated.wait(timeout=30)
    print("seconds from exit to replacement:", [round(each, 3) for each in release_times])


@pytest.fixture(scope="session")
def setup_programs(packaged_apps, tmp_path_factory) -> dict[str, Path]:
    output = tmp_path_factory.mktemp("setup programs")
    programs = {}
    for version, onedir in packaged_apps.items():
        subprocess.run(
            iscc_compile_args(
                find_iscc(),
                iss_path(REPO_ROOT),
                version=parse_semver(version),
                icon=require_console_icon(REPO_ROOT, "win32"),
                source_dir=onedir,
                output_dir=output,
                output_base_filename=f"setup-{version}",
                app_id=TEST_APP_ID,
                display_name=TEST_DISPLAY_NAME,
            ),
            check=True,
        )
        programs[version] = output / f"setup-{version}.exe"
    return programs


def remove_installed_app() -> None:
    STOP_FILE.touch()
    time.sleep(1)
    uninstaller = INSTALL_DIRECTORY / "unins000.exe"
    if uninstaller.exists():
        subprocess.run([uninstaller, "/VERYSILENT", "/SUPPRESSMSGBOXES"], check=True, timeout=120)
        wait_for(
            lambda: True if not uninstaller.exists() else None, seconds=60, what="the uninstall"
        )
    left = list(INSTALL_DIRECTORY.rglob("*")) if INSTALL_DIRECTORY.exists() else []
    print("left after uninstall:", [str(path) for path in left], "shortcut:", SHORTCUT.exists())
    shutil.rmtree(INSTALL_DIRECTORY, ignore_errors=True)
    SHORTCUT.unlink(missing_ok=True)
    STOP_FILE.unlink()


@pytest.fixture
def installed_old_version(setup_programs, exchange_directory, tmp_path) -> Iterator[Path]:
    """A first install by hand, of the old version."""
    remove_installed_app()
    run_hand_install(setup_programs[OLD_VERSION], log=tmp_path / "first-install.log")
    yield INSTALLED_EXE
    remove_installed_app()


def run_hand_install(setup: Path, *, log: Path) -> None:
    subprocess.run(
        [setup, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log}"],
        check=True,
        timeout=SETUP_TIME_LIMIT_SECONDS,
    )


def start_installed_app(command: list[str], *extra: str) -> subprocess.Popen:
    return subprocess.Popen([INSTALLED_EXE, "--start", json.dumps(command), *extra])


def reopened_report(version: str, first_pid: int, *, seconds: float) -> dict:
    return wait_for(
        lambda: next(
            (
                each
                for each in read_reports()
                if each["version"] == version and each["pid"] != first_pid
            ),
            None,
        ),
        seconds=seconds,
        what=f"reopening of version {version}",
    )


def program_folders() -> set[str]:
    return {path.name for path in INSTALL_DIRECTORY.glob("_internal*")}


def read_shortcut() -> tuple[str, str]:
    script = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{SHORTCUT}');"
        "$s.TargetPath; $s.IconLocation"
    )
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script], check=True, capture_output=True, text=True
    )
    target, icon = done.stdout.strip().splitlines()
    return target, icon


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


def test_first_install_has_exe_shortcut_and_icon(installed_old_version, tmp_path):
    assert " " in str(INSTALLED_EXE)
    assert program_folders() == {windows_contents_directory(OLD_VERSION)}
    assert not (INSTALL_DIRECTORY / f"{EXE_NAME}.new").exists()
    target, icon = read_shortcut()
    assert Path(target) == INSTALLED_EXE
    assert icon in {",0", f"{INSTALLED_EXE},0"}
    os.startfile(SHORTCUT)
    report = wait_for_report(OLD_VERSION)
    assert Path(report["executable"]) == INSTALLED_EXE


def test_update_waits_for_a_slow_exit_and_reopens_the_new_version(
    installed_old_version, setup_programs, packaged_apps, tmp_path
):
    log = tmp_path / "slow exit.log"
    command = setup_command(setup_programs[NEW_VERSION], log=log, relaunch=INSTALLED_EXE)
    running = start_installed_app(command, "--exit-after", str(SLOW_EXIT_SECONDS))
    windows: list[SetupWindow] = []
    while running.poll() is None:
        window = read_setup_window()
        if window is not None:
            windows.append(window)
        time.sleep(1)
    report = reopened_report(NEW_VERSION, running.pid, seconds=60)

    new_contents = windows_contents_directory(NEW_VERSION)
    assert Path(report["executable"]) == INSTALLED_EXE
    assert report["arguments"] == []
    assert Path(report["contents_directory"]).name == new_contents
    assert report["pyinstaller_variables"] == {} or all(
        windows_contents_directory(OLD_VERSION) not in value
        for value in report["pyinstaller_variables"].values()
    )
    path_entries = report["path"].split(os.pathsep)
    old_folder = str(INSTALL_DIRECTORY / windows_contents_directory(OLD_VERSION))
    assert old_folder not in path_entries
    assert digest(INSTALLED_EXE) == digest(packaged_apps[NEW_VERSION] / EXE_NAME)
    assert program_folders() == {new_contents}
    assert SHORTCUT.exists()

    print("variables of the reopened app:", report["pyinstaller_variables"])
    waiting = [each for each in windows if any("Waiting for" in text for text in each.texts)]
    print(
        "window samples:",
        [(each.answer_seconds and round(each.answer_seconds, 3)) for each in windows],
        "while waiting:",
        len(waiting),
        "usable buttons:",
        {button for each in windows for button in each.usable_buttons},
    )
    assert len(waiting) >= 5
    for window in waiting:
        assert window.answer_seconds is not None
        assert window.answer_seconds < SLOWEST_WINDOW_ANSWER_SECONDS
        assert window.usable_buttons == ()


def test_exe_held_past_the_limit_leaves_and_reopens_the_old_version(
    installed_old_version, setup_programs, packaged_apps, tmp_path
):
    log = tmp_path / "held exe.log"
    command = setup_command(setup_programs[NEW_VERSION], log=log, relaunch=INSTALLED_EXE)
    started = time.monotonic()
    running = start_installed_app(command)
    report = reopened_report(OLD_VERSION, running.pid, seconds=SETUP_TIME_LIMIT_SECONDS)

    setup_seconds = time.monotonic() - started
    print("setup gave up after", round(setup_seconds, 1), "s, including the copy")
    assert UPDATE_WAIT_SECONDS <= setup_seconds < UPDATE_WAIT_SECONDS + 15
    assert running.poll() is None
    assert report["arguments"] == []
    assert digest(INSTALLED_EXE) == digest(packaged_apps[OLD_VERSION] / EXE_NAME)
    assert windows_contents_directory(OLD_VERSION) in program_folders()
    assert SHORTCUT.exists()
    exit_code = wait_for(
        lambda: EXIT_CODE_FILE.read_text("utf-8") or None if EXIT_CODE_FILE.exists() else None,
        seconds=30,
        what="the end of setup",
    )
    assert int(exit_code) == EXIT_CODE_EXE_NOT_REPLACED

    STOP_FILE.touch()
    running.wait(timeout=30)
    time.sleep(1)
    STOP_FILE.unlink()
    for path in EXCHANGE_DIRECTORY.glob("report-*.json"):
        path.unlink()
    subprocess.Popen([INSTALLED_EXE])
    wait_for_report(OLD_VERSION)


def test_hand_install_closes_a_running_app_and_does_not_reopen_it(
    installed_old_version, setup_programs, packaged_apps, tmp_path
):
    running = subprocess.Popen([INSTALLED_EXE])
    wait_for_report(OLD_VERSION)
    run_hand_install(setup_programs[NEW_VERSION], log=tmp_path / "hand install.log")

    assert running.wait(timeout=10) is not None
    assert digest(INSTALLED_EXE) == digest(packaged_apps[NEW_VERSION] / EXE_NAME)
    assert program_folders() == {windows_contents_directory(NEW_VERSION)}
    time.sleep(5)
    assert [each["version"] for each in read_reports()] == [OLD_VERSION]


def test_hand_install_over_an_app_that_stays_open_changes_nothing_in_use(
    installed_old_version, setup_programs, packaged_apps, tmp_path
):
    running = subprocess.Popen([INSTALLED_EXE])
    wait_for_report(OLD_VERSION)
    done = subprocess.run(
        [
            setup_programs[NEW_VERSION],
            "/SILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/NOCLOSEAPPLICATIONS",
            f"/LOG={tmp_path / 'kept open.log'}",
        ],
        timeout=SETUP_TIME_LIMIT_SECONDS,
    )

    assert done.returncode == EXIT_CODE_EXE_NOT_REPLACED
    assert running.poll() is None
    assert digest(INSTALLED_EXE) == digest(packaged_apps[OLD_VERSION] / EXE_NAME)


@pytest.mark.parametrize("inherit", [False, True])
def test_started_program_gets_nothing_from_the_app(inherit, installed_old_version, tmp_path):
    """The inheriting run shows that the probe can see what the clean-up removes."""
    output = tmp_path / "child.json"
    probe = REPO_ROOT / "scripts" / "tests" / "setup_program_app" / "child_probe.py"
    extra = ["--inherit"] if inherit else []
    start_installed_app([sys._base_executable, str(probe), str(output)], *extra)
    child = wait_for(
        lambda: json.loads(output.read_text("utf-8")) if output.exists() else None,
        seconds=60,
        what="the started program",
    )
    print("inherit:", inherit, child["pyinstaller_names"], repr(child["dll_directory"]))
    app_entries = [
        each for each in child["path"].split(os.pathsep) if str(INSTALL_DIRECTORY) in each
    ]
    if inherit:
        assert child["pyinstaller_names"] and child["dll_directory"]
    else:
        assert child["pyinstaller_names"] == []
        assert child["dll_directory"] == ""
        assert app_entries == []
