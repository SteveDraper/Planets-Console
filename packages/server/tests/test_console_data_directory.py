"""OS console data directory helper for packaged launches."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest
from api.config import ApiConfig
from server.config import load_config, load_packaged_config
from server.console_data_directory import (
    CONSOLE_PACKAGE_DISPLAY_NAME,
    ConsoleDataDirectoryError,
    console_data_directory,
    packaged_file_backend_override_specs,
)


def test_macos_console_data_directory_expands_home():
    home = Path("/tmp/packaged-home")
    with (
        patch("server.console_data_directory.platform.system", return_value="Darwin"),
        patch("server.console_data_directory.Path.home", return_value=home),
    ):
        assert console_data_directory() == (
            home / "Library" / "Application Support" / CONSOLE_PACKAGE_DISPLAY_NAME
        )


def test_windows_console_data_directory_expands_localappdata(monkeypatch):
    local = r"C:\Users\tester\AppData\Local"
    monkeypatch.setenv("LOCALAPPDATA", local)
    with patch("server.console_data_directory.platform.system", return_value="Windows"):
        assert console_data_directory() == Path(local) / CONSOLE_PACKAGE_DISPLAY_NAME


def test_windows_console_data_directory_requires_localappdata(monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    with patch("server.console_data_directory.platform.system", return_value="Windows"):
        with pytest.raises(ConsoleDataDirectoryError, match="LOCALAPPDATA"):
            console_data_directory()


def test_unsupported_platform_raises():
    with patch("server.console_data_directory.platform.system", return_value="Linux"):
        with pytest.raises(ConsoleDataDirectoryError, match="Unsupported"):
            console_data_directory()


def test_console_data_directory_ignores_cwd_config_and_dot_data(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".config.yaml").write_text("api:\n  storage_root: ./.data\n", encoding="utf-8")
    (tmp_path / ".data").mkdir()
    home = tmp_path / "home"
    with (
        patch("server.console_data_directory.platform.system", return_value="Darwin"),
        patch("server.console_data_directory.Path.home", return_value=home),
    ):
        result = console_data_directory()
    assert result == home / "Library" / "Application Support" / CONSOLE_PACKAGE_DISPLAY_NAME
    assert result != Path("./.data")
    assert not result.exists()


def test_packaged_override_specs_set_file_backend_storage_root():
    data_dir = Path("/tmp/packaged-home/Library/Application Support/Planets Console")
    with patch(
        "server.console_data_directory.console_data_directory",
        return_value=data_dir,
    ):
        specs = packaged_file_backend_override_specs()
    assert specs == (
        "api.storage_backend=file",
        f"api.storage_root={data_dir}",
    )


def test_load_packaged_config_ignores_cwd_config_yaml(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".config.yaml").write_text(
        "api:\n  storage_backend: file\n  storage_root: ./.data\n  include_dummy_data: true\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "Library" / "Application Support" / "Planets Console"
    with patch(
        "server.console_data_directory.console_data_directory",
        return_value=data_dir,
    ):
        root = load_packaged_config()
    assert root.api.storage_backend == "file"
    assert root.api.storage_root == str(data_dir)
    assert root.api.include_dummy_data is False
    assert ApiConfig().storage_root == "./.data"


def test_load_packaged_config_loads_operator_yaml_and_warns_about_an_unrecognized_key(
    tmp_path, caplog
):
    data_dir = tmp_path / "Library" / "Application Support" / "Planets Console"
    data_dir.mkdir(parents=True)
    (data_dir / ".config.yaml").write_text(
        "api:\n  compute_diagnostics: true\n  remap_interpreter_backend_to_thread: true\n",
        encoding="utf-8",
    )
    with (
        patch(
            "server.console_data_directory.console_data_directory",
            return_value=data_dir,
        ),
        caplog.at_level(logging.WARNING, logger="server.config"),
    ):
        root = load_packaged_config()
    assert [record.getMessage() for record in caplog.records if record.name == "server.config"] == [
        "Unrecognized config keys: api.remap_interpreter_backend_to_thread"
    ]
    assert root.api.compute_diagnostics is True
    assert root.api.storage_backend == "file"
    assert root.api.storage_root == str(data_dir)


def test_load_packaged_config_operator_yaml_cannot_override_storage_root(tmp_path):
    data_dir = tmp_path / "Library" / "Application Support" / "Planets Console"
    data_dir.mkdir(parents=True)
    (data_dir / ".config.yaml").write_text(
        "api:\n  storage_root: /tmp/elsewhere\n  include_dummy_data: true\n",
        encoding="utf-8",
    )
    with patch(
        "server.console_data_directory.console_data_directory",
        return_value=data_dir,
    ):
        root = load_packaged_config()
    assert root.api.storage_root == str(data_dir)
    assert root.api.include_dummy_data is True


def test_load_packaged_config_prefers_data_dir_yaml_over_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".config.yaml").write_text(
        "api:\n  include_dummy_data: true\n  compute_diagnostics: false\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "Library" / "Application Support" / "Planets Console"
    data_dir.mkdir(parents=True)
    (data_dir / ".config.yaml").write_text(
        "api:\n  compute_diagnostics: true\n",
        encoding="utf-8",
    )
    with patch(
        "server.console_data_directory.console_data_directory",
        return_value=data_dir,
    ):
        root = load_packaged_config()
    assert root.api.compute_diagnostics is True
    assert root.api.include_dummy_data is False


def test_load_packaged_config_extra_overrides_apply_after_packaged_specs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".config.yaml").write_text(
        "api:\n  include_dummy_data: true\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "Library" / "Application Support" / "Planets Console"
    with patch(
        "server.console_data_directory.console_data_directory",
        return_value=data_dir,
    ):
        root = load_packaged_config(override_specs=["server.port=9000"])
    assert root.api.storage_backend == "file"
    assert root.api.storage_root == str(data_dir)
    assert root.api.include_dummy_data is False
    assert root.server.port == 9000


def test_load_config_still_discovers_cwd_yaml_by_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".config.yaml").write_text(
        "server: {}\napi:\n  storage_backend: file\n  storage_root: ./.data\nbff: {}\n",
        encoding="utf-8",
    )
    root = load_config()
    assert root.api.storage_backend == "file"
    assert root.api.storage_root == "./.data"
