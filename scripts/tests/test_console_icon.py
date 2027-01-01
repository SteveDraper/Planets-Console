"""App icon files: required sizes, and the browser tab icon."""

from __future__ import annotations

from pathlib import Path

import pytest
from console_icon import (
    FAVICON_RELATIVE,
    MACOS_ICON_RELATIVE,
    MACOS_ICON_SIZES,
    SMALL_ARTWORK_RELATIVE,
    WINDOWS_ICON_RELATIVE,
    WINDOWS_ICON_SIZES,
    icns_pixel_sizes,
    ico_pixel_sizes,
    require_console_icon,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_committed_mac_icon_has_every_size_that_macos_draws_without_a_gray_tile():
    assert MACOS_ICON_SIZES == {64, 128, 256, 512, 1024}
    path = require_console_icon(REPO_ROOT, "darwin")
    assert path == REPO_ROOT / MACOS_ICON_RELATIVE
    assert icns_pixel_sizes(path.read_bytes()) == MACOS_ICON_SIZES


def test_committed_windows_icon_has_every_required_size():
    assert {16, 24, 32, 48, 64, 256} <= WINDOWS_ICON_SIZES
    path = require_console_icon(REPO_ROOT, "win32")
    assert path == REPO_ROOT / WINDOWS_ICON_RELATIVE
    assert ico_pixel_sizes(path.read_bytes()) == WINDOWS_ICON_SIZES


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_missing_icon_is_refused(tmp_path, platform):
    with pytest.raises(FileNotFoundError, match="app icon is missing"):
        require_console_icon(tmp_path, platform)


@pytest.mark.parametrize(
    ("platform", "relative", "content", "message"),
    [
        ("darwin", MACOS_ICON_RELATIVE, b"icns\x00\x00\x00\x08", "no image at"),
        ("darwin", MACOS_ICON_RELATIVE, b"", "not a macOS icon file"),
        ("darwin", MACOS_ICON_RELATIVE, b"not an icon at all", "not a macOS icon file"),
        ("win32", WINDOWS_ICON_RELATIVE, b"\x00\x00\x01\x00\x00\x00", "no image at"),
        ("win32", WINDOWS_ICON_RELATIVE, b"", "not a Windows icon file"),
        ("win32", WINDOWS_ICON_RELATIVE, b"not an icon at all", "not a Windows icon file"),
    ],
)
def test_unusable_icon_is_refused(tmp_path, platform, relative, content, message):
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    with pytest.raises(ValueError, match=message):
        require_console_icon(tmp_path, platform)


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_truncated_icon_is_refused(tmp_path, platform):
    committed = require_console_icon(REPO_ROOT, platform)
    path = tmp_path / committed.relative_to(REPO_ROOT)
    path.parent.mkdir(parents=True)
    path.write_bytes(committed.read_bytes()[:-1])
    with pytest.raises(ValueError, match="icon file"):
        require_console_icon(tmp_path, platform)


def test_browser_tab_shows_the_small_artwork_and_the_app_name():
    favicon = (REPO_ROOT / FAVICON_RELATIVE).read_text(encoding="utf-8")
    assert favicon == (REPO_ROOT / SMALL_ARTWORK_RELATIVE).read_text(encoding="utf-8")
    page = (REPO_ROOT / "packages" / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'href="/favicon.svg"' in page
    assert "<title>Planets Console</title>" in page
