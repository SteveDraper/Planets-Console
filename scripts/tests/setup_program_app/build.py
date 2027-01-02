"""Package the tiny app with PyInstaller, in the same layout as the console."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from bundle_console_package import BUNDLE_NAME
from console_icon import require_console_icon

from tests.setup_program_app.app import VERSION_FILE_NAME

REPO_ROOT = Path(__file__).resolve().parents[3]
APP_ENTRY = Path(__file__).resolve().with_name("app.py")


def build_app(work_directory: Path, *, version: str, contents_directory: str) -> Path:
    """Build one version and return its onedir folder."""
    work_directory.mkdir(parents=True)
    version_file = work_directory / VERSION_FILE_NAME
    version_file.write_text(f"{version}\n", encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--onedir",
            "--windowed",
            f"--name={BUNDLE_NAME}",
            f"--contents-directory={contents_directory}",
            f"--icon={require_console_icon(REPO_ROOT, 'win32')}",
            f"--add-data={version_file}:.",
            f"--paths={REPO_ROOT / 'packages' / 'server'}",
            f"--paths={REPO_ROOT / 'packages' / 'api'}",
            f"--paths={REPO_ROOT / 'scripts'}",
            f"--distpath={work_directory / 'dist'}",
            f"--workpath={work_directory / 'build'}",
            f"--specpath={work_directory}",
            str(APP_ENTRY),
        ],
        check=True,
    )
    return work_directory / "dist" / BUNDLE_NAME
