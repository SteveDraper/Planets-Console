"""BFF shell bootstrap routes."""

import pytest
from api.config import ApiConfig
from api.config import set_config as set_api_config
from api.console_release import ConsolePlatform, SemVer
from api.services.console_update_service import (
    install_console_updater,
    reset_console_updater_for_tests,
)
from api.services.console_updater import ConsoleUpdater
from api.storage_factory import clear_backend_cache
from bff.app import app
from bff.config import BffConfig
from bff.config import set_config as set_bff_config
from bff.diagnostics_buffer import get_diagnostics_buffer
from fastapi.testclient import TestClient

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset():
    clear_backend_cache()
    set_bff_config(BffConfig())
    get_diagnostics_buffer().clear()
    set_api_config(
        ApiConfig(
            storage_backend="ephemeral",
            storage_asset_path=None,
            include_dummy_data=False,
        )
    )
    yield
    reset_console_updater_for_tests()
    clear_backend_cache()


def test_shell_bootstrap_null_when_unconfigured():
    response = client.get("/shell/bootstrap")
    assert response.status_code == 200
    assert response.json() == {
        "showInitialGame": None,
        "computeDiagnosticsEnabled": False,
        "canCheckForUpdates": False,
    }


def test_shell_bootstrap_can_check_for_updates_when_a_package_is_installed():
    install_console_updater(ConsoleUpdater(SemVer(0, 1, 9), ConsolePlatform.MACOS_ARM64))
    response = client.get("/shell/bootstrap")
    assert response.status_code == 200
    assert response.json()["canCheckForUpdates"] is True


def test_shell_bootstrap_returns_trimmed_game_id():
    set_bff_config(BffConfig(show_initial_game="  628580  "))
    response = client.get("/shell/bootstrap")
    assert response.status_code == 200
    assert response.json() == {
        "showInitialGame": "628580",
        "computeDiagnosticsEnabled": False,
        "canCheckForUpdates": False,
    }


def test_shell_bootstrap_preserves_game_id_when_diagnostics_enabled():
    set_bff_config(BffConfig(show_initial_game="  628580  ", diagnostics_buffer_size=10))
    response = client.get("/shell/bootstrap?includeDiagnostics=true")
    assert response.status_code == 200
    assert response.json()["showInitialGame"] == "628580"
    assert "diagnostics" in response.json()
