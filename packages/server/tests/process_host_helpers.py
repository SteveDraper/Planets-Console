"""A primary process host launch with the server, browser and native loop replaced."""

from __future__ import annotations

from pathlib import Path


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


def swap_folders(first: Path, second: Path) -> None:
    """Exchange two folders on any platform, as the macOS call does in one step."""
    aside = first.with_name(f"{first.name}-aside")
    first.rename(aside)
    second.rename(first)
    aside.rename(second)
