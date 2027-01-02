"""Installing a console version on Windows, run for real against a tiny packaged app."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from bundle_console_package import BUNDLE_NAME
from server.package_identity import windows_contents_directory

from tests.setup_program_app.app import EXCHANGE_DIRECTORY, STOP_FILE
from tests.setup_program_app.build import build_app

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="runs Windows programs")

OLD_VERSION = "0.0.1"
NEW_VERSION = "0.0.2"
EXE_NAME = f"{BUNDLE_NAME}.exe"
REPLACE_REPETITIONS = 10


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
