"""The fake installer keeps the contract that real installers keep."""

import pytest
from api.console_installer import ConsoleInstallError
from api.models.console_update import ConsoleUpdateFailureReason
from api_test_support.console_installer_contract import ConsoleInstallerContract

from tests.console_installer_fakes import FakeConsoleInstaller, FakeStep


class TestFakeConsoleInstaller(ConsoleInstallerContract):
    @pytest.fixture
    def installer(self, tmp_path):
        return FakeConsoleInstaller(tmp_path)

    @pytest.fixture
    def refusing_installer(self, tmp_path):
        refusal = ConsoleInstallError(
            ConsoleUpdateFailureReason.FOLDER_NOT_WRITABLE, "The folder is read-only."
        )
        return FakeConsoleInstaller(tmp_path, open_step=FakeStep(error=refusal))
