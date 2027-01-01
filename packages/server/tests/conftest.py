"""Fixtures shared by the process host suites."""

import pytest
from api.services.console_update_service import reset_console_updater_for_tests


@pytest.fixture
def stub_hard_exit(monkeypatch):
    """Record exit codes instead of ending the test process."""
    codes: list[int] = []
    monkeypatch.setattr(
        "server.process_host.runtime.exit_without_interpreter_teardown", codes.append
    )
    return codes


@pytest.fixture
def empty_updater_slot():
    yield
    reset_console_updater_for_tests()
