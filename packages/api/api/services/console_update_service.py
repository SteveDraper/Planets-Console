"""The process's console updater: present exactly when it runs from an installed package."""

from __future__ import annotations

from api.exceptions import NotFoundError
from api.services.console_updater import ConsoleUpdater

_console_updater: ConsoleUpdater | None = None


def install_console_updater(updater: ConsoleUpdater) -> None:
    """Set the updater for this process (called once by the process host, before it serves)."""
    global _console_updater
    _console_updater = updater


def get_console_updater() -> ConsoleUpdater:
    """Return this process's updater.

    Raises ``NotFoundError`` when no console package is installed.
    """
    if _console_updater is None:
        raise NotFoundError("This console does not run from an installed package.")
    return _console_updater


def can_check_for_console_update() -> bool:
    """True when this process runs from an installed console package."""
    return _console_updater is not None


def reset_console_updater_for_tests() -> None:
    """Empty the slot, as in a process that does not run from an installed package."""
    global _console_updater
    _console_updater = None
