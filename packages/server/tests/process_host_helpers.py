"""A primary process host launch with the server, browser and native loop replaced."""

from __future__ import annotations

import sys
from pathlib import Path

from api.console_release import SemVer
from server.package_identity import VERSION_SIDECAR_NAME, write_version_sidecar


class FakeUvicornServer:
    should_exit = False

    def run(self) -> None:
        return None


def stub_primary_server(monkeypatch, tmp_path, *, wait_for_health, open_spa) -> None:
    dist = tmp_path / "spa"
    dist.mkdir()
    monkeypatch.setattr("server.process_host.runtime.apply_frontend_dist_env", lambda: dist)
    monkeypatch.setattr(
        "server.process_host.runtime.next_free_loopback_port",
        lambda start=8000: 8123,
    )
    monkeypatch.setattr("server.process_host.runtime._configure_packaged_server", lambda port: None)
    monkeypatch.setattr(
        "server.process_host.runtime._build_uvicorn_server",
        lambda port: FakeUvicornServer(),
    )
    monkeypatch.setattr("server.process_host.runtime.wait_for_health", wait_for_health)
    monkeypatch.setattr("server.process_host.runtime.open_spa", open_spa)
    monkeypatch.setattr("server.process_host.runtime._run_native_loop", lambda session: None)


def freeze_process_host(
    monkeypatch, tmp_path, *, os_platform: str, program: Path, version: SemVer
) -> None:
    """Make the host see itself as ``version`` of the package, run from ``program``."""
    write_version_sidecar(tmp_path / VERSION_SIDECAR_NAME, str(version))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(sys, "platform", os_platform)
    monkeypatch.setattr(sys, "executable", str(program))
    monkeypatch.setattr(
        "server.process_host.macos_installer.load_folder_exchange", lambda: swap_folders
    )


def swap_folders(first: Path, second: Path) -> None:
    """Exchange two folders on any platform, as the macOS call does in one step."""
    aside = first.with_name(f"{first.name}-aside")
    first.rename(aside)
    second.rename(first)
    aside.rename(second)
