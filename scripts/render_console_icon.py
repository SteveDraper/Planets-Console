#!/usr/bin/env python3
"""Draw the app icon files from the SVG artwork in ``assets/app-icon``.

Writes the macOS ``.icns``, the Windows ``.ico`` and the browser tab icon. Run it after the
artwork changes and commit the results. It needs macOS (``iconutil``) and Google Chrome.

Usage:
  make console_icon
"""

from __future__ import annotations

import io
import shutil
import struct
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import typer
from console_icon import (
    ARTWORK_RELATIVE,
    FAVICON_RELATIVE,
    MACOS_ICON_RELATIVE,
    SMALL_ARTWORK_RELATIVE,
    WINDOWS_ICON_RELATIVE,
    WINDOWS_ICON_SIZES,
    require_console_icon,
)
from PIL import Image
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[1]

# Larger images use the full artwork.
SMALL_ARTWORK_MAX_PIXELS = 48
# macOS icons keep the standard margin around the tile. Windows icons fill the image.
MACOS_VIEW_BOX = "0 0 1024 1024"
WINDOWS_VIEW_BOX = "88 88 848 848"
# Windows reads uncompressed images at every size, and PNG only at 256.
ICO_PNG_PIXELS = 256

ICONSET_IMAGES = (
    (64, "icon_32x32@2x.png"),
    (128, "icon_128x128.png"),
    (256, "icon_128x128@2x.png"),
    (256, "icon_256x256.png"),
    (512, "icon_256x256@2x.png"),
    (512, "icon_512x512.png"),
    (1024, "icon_512x512@2x.png"),
)

RenderArtwork = Callable[[int, str], bytes]


def _icon_bitmap(png: bytes) -> bytes:
    """The uncompressed image format inside an ``.ico``: header, BGRA rows, empty mask."""
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    width, height = image.size
    pixels = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes("raw", "BGRA")
    # The height counts the color rows and the mask rows. Mask rows are padded to 4 bytes.
    header = struct.pack("<IiiHHIIiiII", 40, width, height * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    mask = bytes((width + 31) // 32 * 4 * height)
    return header + pixels + mask


def _ico(images: dict[int, bytes]) -> bytes:
    entries, body = b"", b""
    offset = 6 + 16 * len(images)
    for pixels, png in sorted(images.items()):
        content = png if pixels >= ICO_PNG_PIXELS else _icon_bitmap(png)
        edge = pixels % 256
        entries += struct.pack(
            "<BBBBHHII", edge, edge, 0, 0, 1, 32, len(content), offset + len(body)
        )
        body += content
    return struct.pack("<HHH", 0, 1, len(images)) + entries + body


def _write_icns(path: Path, render: RenderArtwork) -> None:
    with tempfile.TemporaryDirectory() as work_dir:
        iconset = Path(work_dir) / "planets-console.iconset"
        iconset.mkdir()
        for pixels, name in ICONSET_IMAGES:
            (iconset / name).write_bytes(render(pixels, MACOS_VIEW_BOX))
        subprocess.run(["iconutil", "-c", "icns", "-o", str(path), str(iconset)], check=True)


def main() -> None:
    """Draw the app icon files."""
    artwork = (REPO_ROOT / ARTWORK_RELATIVE).read_text(encoding="utf-8")
    small_artwork = (REPO_ROOT / SMALL_ARTWORK_RELATIVE).read_text(encoding="utf-8")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        page = browser.new_page()

        def render(pixels: int, view_box: str) -> bytes:
            svg = small_artwork if pixels <= SMALL_ARTWORK_MAX_PIXELS else artwork
            page.set_viewport_size({"width": pixels, "height": pixels})
            page.set_content(
                "<style>body{margin:0}svg{display:block;width:100vw;height:100vh}</style>" + svg
            )
            page.locator("svg").evaluate(
                "(svg, viewBox) => svg.setAttribute('viewBox', viewBox)", view_box
            )
            return page.screenshot(omit_background=True)

        _write_icns(REPO_ROOT / MACOS_ICON_RELATIVE, render)
        (REPO_ROOT / WINDOWS_ICON_RELATIVE).write_bytes(
            _ico({pixels: render(pixels, WINDOWS_VIEW_BOX) for pixels in WINDOWS_ICON_SIZES})
        )
        browser.close()
    shutil.copyfile(REPO_ROOT / SMALL_ARTWORK_RELATIVE, REPO_ROOT / FAVICON_RELATIVE)
    for platform in ("darwin", "win32"):
        typer.echo(require_console_icon(REPO_ROOT, platform).relative_to(REPO_ROOT))
    typer.echo(FAVICON_RELATIVE)


if __name__ == "__main__":
    typer.run(main)
