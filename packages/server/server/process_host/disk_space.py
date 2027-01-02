"""Check for free disk space before an update uses it."""

from __future__ import annotations

import shutil
from pathlib import Path

from api.console_installer import ConsoleInstallError
from api.models.console_update import ConsoleUpdateFailureReason


def folder_size(folder: Path) -> int:
    return sum(
        (parent / name).lstat().st_size for parent, _, names in folder.walk() for name in names
    )


def require_free_space(folder: Path, size: int) -> None:
    """Raise ``ConsoleInstallError`` unless the volume of ``folder`` has ``size`` bytes free."""
    free = shutil.disk_usage(folder).free
    if free < size:
        raise ConsoleInstallError(
            ConsoleUpdateFailureReason.DISK_FULL,
            f"{folder} has {free} bytes free, and the update needs {size}",
        )
