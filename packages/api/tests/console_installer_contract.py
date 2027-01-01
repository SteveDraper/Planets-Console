"""What every ``ConsoleInstaller`` must do, as tests that each implementation's suite inherits.

Imports nothing from ``tests``, so that a suite in another package can load this file.
"""

from __future__ import annotations

import pytest
from api.console_installer import ConsoleInstaller, ConsoleInstallError
from api.console_release import SemVer


class ConsoleInstallerContract:
    """A subclass provides the two fixtures; each installer has no workspace at the start."""

    @pytest.fixture
    def installer(self) -> ConsoleInstaller:
        """An installer whose every step succeeds, for any installer file."""
        raise NotImplementedError

    @pytest.fixture
    def refusing_installer(self) -> ConsoleInstaller:
        """An installer whose installed app cannot be replaced."""
        raise NotImplementedError

    def test_each_workspace_is_a_new_folder_and_a_leftover_until_discarded(self, installer):
        first = installer.open_workspace()
        second = installer.open_workspace()
        assert first.is_dir()
        assert second.is_dir()
        assert sorted(installer.leftover_workspaces()) == sorted([first, second])

        (first / "installer").write_bytes(b"installer")
        installer.discard_workspace(first)
        assert not first.exists()
        assert installer.leftover_workspaces() == [second]

    def test_preparing_keeps_the_workspace_and_can_be_discarded(self, installer):
        workspace = installer.open_workspace()
        installer_file = workspace / "installer"
        installer_file.write_bytes(b"installer")

        installer.prepare(installer_file, SemVer(0, 1, 12), workspace)
        assert installer.leftover_workspaces() == [workspace]

        installer.discard_workspace(workspace)
        assert installer.leftover_workspaces() == []

    def test_a_refusal_leaves_no_workspace(self, refusing_installer):
        with pytest.raises(ConsoleInstallError):
            refusing_installer.open_workspace()
        assert refusing_installer.leftover_workspaces() == []
