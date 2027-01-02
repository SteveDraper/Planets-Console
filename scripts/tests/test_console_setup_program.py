"""Installing a console version on Windows, run for real against a tiny packaged app."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("runs Windows programs", allow_module_level=True)

from api.console_release import parse_semver
from console_icon import require_console_icon
from server.package_identity import WINDOWS_CONTENTS_DIRECTORY_PREFIX, windows_contents_directory
from server.process_host.windows_installer import read_installed_folder, setup_command
from wrap_console_package import find_iscc, iscc_compile_args, iss_path

from tests.setup_program_app.app import EXCHANGE_DIRECTORY, EXIT_CODE_FILE
from tests.setup_program_app.build import REPO_ROOT, build_app
from tests.setup_program_app.installed_app import (
    APP_ID,
    DISPLAY_NAME,
    EXE_NAME,
    INSTALL_DIRECTORY,
    INSTALLED_EXE,
    SETUP_TIME_LIMIT_SECONDS,
    SHORTCUT,
    assert_uninstall_leaves_nothing,
    digest,
    forget_registration,
    hand_install_command,
    install_by_hand,
    program_folders,
    read_reports,
    read_shortcut,
    refused_registration,
    remove_every_trace,
    start_installed_app,
    stop_running_apps,
    uninstall,
    wait_for,
    wait_for_report,
    wait_until,
)
from tests.setup_program_app.setup_window import SetupWindow, read_setup_window

OLD_VERSION = "0.0.1"
NEW_VERSION = "0.0.2"
OLD_CONTENTS = windows_contents_directory(OLD_VERSION)
NEW_CONTENTS = windows_contents_directory(NEW_VERSION)
# An app with the unversioned program folder of releases up to 0.1.12.
UNVERSIONED_FOLDER_VERSION = "0.0.0"

SLOW_EXIT_SECONDS = 20
SLOWEST_WINDOW_ANSWER_SECONDS = 0.25
# UpdateWaitSeconds in console_package.iss.
UPDATE_WAIT_SECONDS = 60
# ExitCodeExeNotReplaced in console_package.iss.
EXIT_CODE_EXE_NOT_REPLACED = 100


@pytest.fixture(scope="session")
def packaged_apps(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("packaged apps")
    contents_directories = {
        UNVERSIONED_FOLDER_VERSION: WINDOWS_CONTENTS_DIRECTORY_PREFIX,
        OLD_VERSION: OLD_CONTENTS,
        NEW_VERSION: NEW_CONTENTS,
    }
    return {
        version: build_app(root / version, version=version, contents_directory=contents_directory)
        for version, contents_directory in contents_directories.items()
    }


@pytest.fixture(scope="session")
def setup_programs(packaged_apps, tmp_path_factory) -> dict[str, Path]:
    output = tmp_path_factory.mktemp("setup programs")
    programs = {}
    for version in (OLD_VERSION, NEW_VERSION):
        subprocess.run(
            iscc_compile_args(
                find_iscc(),
                iss_path(REPO_ROOT),
                version=parse_semver(version),
                icon=require_console_icon(REPO_ROOT, "win32"),
                source_dir=packaged_apps[version],
                output_dir=output,
                output_base_filename=f"setup-{version}",
                app_id=APP_ID,
                display_name=DISPLAY_NAME,
            ),
            check=True,
        )
        programs[version] = output / f"setup-{version}.exe"
    return programs


@pytest.fixture
def nothing_installed() -> Iterator[None]:
    shutil.rmtree(EXCHANGE_DIRECTORY, ignore_errors=True)
    EXCHANGE_DIRECTORY.mkdir()
    remove_every_trace()
    yield
    remove_every_trace()


@pytest.fixture
def old_version(nothing_installed, setup_programs, tmp_path) -> None:
    """The old version, installed by hand."""
    assert install_by_hand(setup_programs[OLD_VERSION], log=tmp_path / "old version.log") == 0


@pytest.fixture
def update_log(tmp_path) -> Path:
    return tmp_path / "update.log"


@pytest.fixture
def update_command(setup_programs, update_log) -> list[str]:
    """What the app starts to replace itself with the new version."""
    return setup_command(setup_programs[NEW_VERSION], log=update_log, relaunch=INSTALLED_EXE)


@pytest.fixture
def assert_installed(packaged_apps):
    """Check that a version is the installed one, and that it starts through its shortcut."""

    def check(version: str) -> None:
        assert digest(INSTALLED_EXE) == digest(packaged_apps[version] / EXE_NAME)
        stop_running_apps()
        os.startfile(SHORTCUT)
        assert Path(wait_for_report(version)["executable"]) == INSTALLED_EXE

    return check


def started_setup_exit_code() -> int:
    """Exit code of the setup that the installed app started."""
    return int(
        wait_for(
            lambda: EXIT_CODE_FILE.read_text("utf-8") or None if EXIT_CODE_FILE.exists() else None,
            seconds=SETUP_TIME_LIMIT_SECONDS,
            what="the end of setup",
        )
    )


def test_a_running_exe_cannot_be_replaced(old_version, packaged_apps):
    """Setup relies on this to wait for the app. ``Path.replace`` makes the same call as setup."""
    new_exe = INSTALL_DIRECTORY / "new.exe"
    shutil.copy2(packaged_apps[NEW_VERSION] / EXE_NAME, new_exe)
    start_installed_app()
    wait_for_report(OLD_VERSION)
    with pytest.raises(PermissionError):
        new_exe.replace(INSTALLED_EXE)
    assert digest(INSTALLED_EXE) == digest(packaged_apps[OLD_VERSION] / EXE_NAME)

    stop_running_apps()

    def is_replaced() -> bool:
        # Windows can refuse for a moment after the exit, which is why setup tries again too.
        try:
            new_exe.replace(INSTALLED_EXE)
        except PermissionError:
            return False
        return True

    wait_until(is_replaced, seconds=10, what="the replacement")
    assert digest(INSTALLED_EXE) == digest(packaged_apps[NEW_VERSION] / EXE_NAME)


class TestInstallByHand:
    def test_first_install_has_exe_shortcut_and_icon(self, old_version, assert_installed):
        assert " " in str(INSTALLED_EXE)
        assert program_folders() == {OLD_CONTENTS}
        target, icon = read_shortcut()
        assert Path(target) == INSTALLED_EXE
        assert icon in {",0", f"{INSTALLED_EXE},0"}
        assert_installed(OLD_VERSION)

    def test_the_app_can_tell_which_folder_setup_installed_to(self, old_version):
        assert INSTALL_DIRECTORY.samefile(read_installed_folder(APP_ID))
        uninstall()
        assert read_installed_folder(APP_ID) is None

    def test_closes_a_running_app_and_does_not_reopen_it(
        self, old_version, setup_programs, assert_installed, tmp_path
    ):
        running = start_installed_app()
        wait_for_report(OLD_VERSION)
        assert install_by_hand(setup_programs[NEW_VERSION], log=tmp_path / "new.log") == 0
        running.wait(timeout=10)
        assert program_folders() == {NEW_CONTENTS}
        time.sleep(5)
        assert [report["version"] for report in read_reports()] == [OLD_VERSION]
        assert_installed(NEW_VERSION)

    def test_leaves_an_app_that_stays_open_as_it_is(
        self, old_version, setup_programs, assert_installed, tmp_path
    ):
        running = start_installed_app()
        wait_for_report(OLD_VERSION)
        exit_code = install_by_hand(
            setup_programs[NEW_VERSION], "/NOCLOSEAPPLICATIONS", log=tmp_path / "new.log"
        )
        assert exit_code == EXIT_CODE_EXE_NOT_REPLACED
        assert running.poll() is None
        assert_installed(OLD_VERSION)

    def test_same_version_again(self, old_version, setup_programs, assert_installed, tmp_path):
        assert install_by_hand(setup_programs[OLD_VERSION], log=tmp_path / "again.log") == 0
        assert program_folders() == {OLD_CONTENTS}
        assert_installed(OLD_VERSION)

    def test_replaces_an_unversioned_program_folder(
        self, old_version, packaged_apps, setup_programs, assert_installed, tmp_path
    ):
        shutil.rmtree(INSTALL_DIRECTORY / OLD_CONTENTS)
        shutil.copytree(
            packaged_apps[UNVERSIONED_FOLDER_VERSION], INSTALL_DIRECTORY, dirs_exist_ok=True
        )
        assert_installed(UNVERSIONED_FOLDER_VERSION)
        stop_running_apps()
        assert install_by_hand(setup_programs[NEW_VERSION], log=tmp_path / "new.log") == 0
        assert program_folders() == {NEW_CONTENTS}
        assert_installed(NEW_VERSION)

    def test_killed_during_the_copy_leaves_a_version_that_starts(
        self, old_version, setup_programs, assert_installed, tmp_path
    ):
        # The running app keeps setup from replacing the exe before the kill.
        start_installed_app()
        wait_for_report(OLD_VERSION)
        command = hand_install_command(setup_programs[NEW_VERSION], log=tmp_path / "killed.log")
        setup = subprocess.Popen([*command, "/NOCLOSEAPPLICATIONS"])
        wait_until(
            lambda: NEW_CONTENTS in program_folders(), seconds=60, what="the start of the copy"
        )
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(setup.pid)], check=True)
        setup.wait(timeout=30)
        assert_installed(OLD_VERSION)

        stop_running_apps()
        assert install_by_hand(setup_programs[NEW_VERSION], log=tmp_path / "again.log") == 0
        assert program_folders() == {NEW_CONTENTS}
        assert_installed(NEW_VERSION)


class TestUpdateFromTheApp:
    def test_waits_for_a_slow_exit_and_reopens_the_new_version(
        self, old_version, update_command, assert_installed
    ):
        running = start_installed_app(update_command, "--exit-after", str(SLOW_EXIT_SECONDS))
        windows: list[SetupWindow] = []
        while running.poll() is None:
            if (window := read_setup_window()) is not None:
                windows.append(window)
            time.sleep(1)
        report = wait_for_report(NEW_VERSION, other_than_pid=running.pid)

        assert Path(report["executable"]) == INSTALLED_EXE
        assert report["arguments"] == []
        assert Path(report["contents_directory"]).name == NEW_CONTENTS
        assert all(OLD_CONTENTS not in each for each in report["pyinstaller_variables"].values())
        assert str(INSTALL_DIRECTORY / OLD_CONTENTS) not in report["path"].split(os.pathsep)
        assert program_folders() == {NEW_CONTENTS}
        assert_installed(NEW_VERSION)

        waiting = [each for each in windows if any("Waiting for" in text for text in each.texts)]
        assert len(waiting) >= 5
        for window in waiting:
            assert window.answer_seconds is not None
            assert window.answer_seconds < SLOWEST_WINDOW_ANSWER_SECONDS
            assert window.usable_buttons == ()

    def test_exe_held_past_the_limit_leaves_and_reopens_the_old_version(
        self, old_version, update_command, assert_installed
    ):
        started = time.monotonic()
        running = start_installed_app(update_command)
        report = wait_for_report(
            OLD_VERSION, other_than_pid=running.pid, seconds=SETUP_TIME_LIMIT_SECONDS
        )
        # Includes the start of the app and setup, the copy and the reopening.
        assert UPDATE_WAIT_SECONDS <= time.monotonic() - started < UPDATE_WAIT_SECONDS + 30
        assert running.poll() is None
        assert report["arguments"] == []
        assert OLD_CONTENTS in program_folders()
        assert started_setup_exit_code() == EXIT_CODE_EXE_NOT_REPLACED
        assert_installed(OLD_VERSION)

    def test_failed_copy_leaves_and_reopens_the_old_version(
        self, old_version, update_command, assert_installed
    ):
        # A file where the new program folder has to go.
        (INSTALL_DIRECTORY / NEW_CONTENTS).touch()
        running = start_installed_app(update_command)
        wait_for_report(OLD_VERSION, other_than_pid=running.pid)
        assert started_setup_exit_code() not in {0, EXIT_CODE_EXE_NOT_REPLACED}
        assert_installed(OLD_VERSION)

    def test_failure_at_the_last_step_keeps_the_old_version_and_its_shortcut(
        self, old_version, update_command, assert_installed
    ):
        with refused_registration():
            running = start_installed_app(update_command)
            wait_for_report(OLD_VERSION, other_than_pid=running.pid)
            assert started_setup_exit_code() not in {0, EXIT_CODE_EXE_NOT_REPLACED}
        assert program_folders() == {OLD_CONTENTS}
        assert_installed(OLD_VERSION)

    def test_a_second_setup_changes_nothing_and_the_first_goes_on(
        self, old_version, update_command, update_log, setup_programs, assert_installed, tmp_path
    ):
        running = start_installed_app(update_command)
        wait_until(
            lambda: (INSTALL_DIRECTORY / f"{EXE_NAME}.new").exists(), seconds=60, what="the copy"
        )
        # The app starts no second setup while it cannot delete the log of the first.
        with pytest.raises(PermissionError):
            update_log.unlink()
        second = install_by_hand(setup_programs[OLD_VERSION], log=tmp_path / "second.log")
        assert second not in {0, EXIT_CODE_EXE_NOT_REPLACED}
        running.kill()
        wait_for_report(NEW_VERSION)
        assert_installed(NEW_VERSION)

    @pytest.mark.parametrize("inherit", [False, True])
    def test_started_program_gets_nothing_from_the_app(self, inherit, old_version, tmp_path):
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
        if inherit:
            assert child["pyinstaller_names"]
            assert child["dll_directory"]
        else:
            assert child["pyinstaller_names"] == []
            assert child["dll_directory"] == ""
            assert str(INSTALL_DIRECTORY) not in child["path"]


class TestUninstall:
    def test_after_an_update(self, old_version, setup_programs, tmp_path):
        assert install_by_hand(setup_programs[NEW_VERSION], log=tmp_path / "new.log") == 0
        assert_uninstall_leaves_nothing()

    def test_after_a_failed_update(self, old_version, setup_programs, tmp_path):
        start_installed_app()
        wait_for_report(OLD_VERSION)
        install_by_hand(
            setup_programs[NEW_VERSION], "/NOCLOSEAPPLICATIONS", log=tmp_path / "new.log"
        )
        stop_running_apps()
        assert program_folders() == {OLD_CONTENTS, NEW_CONTENTS}
        assert_uninstall_leaves_nothing()

    def test_after_a_first_install_that_was_killed_and_run_again(
        self, old_version, setup_programs, assert_installed, tmp_path
    ):
        forget_registration()
        assert install_by_hand(setup_programs[OLD_VERSION], log=tmp_path / "again.log") == 0
        assert_installed(OLD_VERSION)
        stop_running_apps()
        assert_uninstall_leaves_nothing()
