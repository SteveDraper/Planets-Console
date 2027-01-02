"""The app icon files that the console package ships.

``render_console_icon.py`` draws them from the SVG artwork. The bundler and the installer
wrapper only read the committed files, so a release build needs no drawing tools.
"""

from __future__ import annotations

import struct
from collections.abc import Set as AbstractSet
from pathlib import Path

APP_ICON_DIR_RELATIVE = Path("assets") / "app-icon"
ARTWORK_RELATIVE = APP_ICON_DIR_RELATIVE / "planets-console.svg"
SMALL_ARTWORK_RELATIVE = APP_ICON_DIR_RELATIVE / "planets-console-small.svg"
MACOS_ICON_RELATIVE = APP_ICON_DIR_RELATIVE / "planets-console.icns"
WINDOWS_ICON_RELATIVE = APP_ICON_DIR_RELATIVE / "planets-console.ico"
FAVICON_RELATIVE = Path("packages") / "frontend" / "public" / "favicon.svg"

# No 16 or 32: recent macOS puts any image at those sizes on a gray tile. Without them it scales
# a larger image down and adds no tile.
MACOS_ICON_SIZES = frozenset({64, 128, 256, 512, 1024})
# The sizes Windows asks for at 100% to 200% display scaling, plus 256 for large views.
WINDOWS_ICON_SIZES = frozenset({16, 20, 24, 32, 40, 48, 64, 128, 256})

_ICO_HEADER = struct.Struct("<HHH")
_ICO_ENTRY = struct.Struct("<BBBBHHII")
_ICNS_CHUNK_HEADER = struct.Struct(">4sI")
_ICNS_PIXEL_SIZES = {
    b"ic04": 16,
    b"ic05": 32,
    b"ic11": 32,
    b"ic12": 64,
    b"ic07": 128,
    b"ic13": 256,
    b"ic08": 256,
    b"ic14": 512,
    b"ic09": 512,
    b"ic10": 1024,
}


def ico_pixel_sizes(content: bytes) -> frozenset[int]:
    """Pixel widths of the images in a Windows ``.ico``."""
    if len(content) < _ICO_HEADER.size:
        raise ValueError("not a Windows icon file")
    reserved, kind, count = _ICO_HEADER.unpack_from(content)
    if (reserved, kind) != (0, 1) or len(content) < _ICO_HEADER.size + count * _ICO_ENTRY.size:
        raise ValueError("not a Windows icon file")
    sizes = set()
    for index in range(count):
        width, *_, length, offset = _ICO_ENTRY.unpack_from(
            content, _ICO_HEADER.size + index * _ICO_ENTRY.size
        )
        if offset + length > len(content):
            raise ValueError("Windows icon file is truncated")
        # A width byte of 0 means 256.
        sizes.add(width or 256)
    return frozenset(sizes)


def icns_pixel_sizes(content: bytes) -> frozenset[int]:
    """Pixel widths of the images in a macOS ``.icns``."""
    if len(content) < _ICNS_CHUNK_HEADER.size:
        raise ValueError("not a macOS icon file")
    magic, total = _ICNS_CHUNK_HEADER.unpack_from(content)
    if magic != b"icns" or total != len(content):
        raise ValueError("not a macOS icon file")
    sizes = set()
    offset = _ICNS_CHUNK_HEADER.size
    while offset + _ICNS_CHUNK_HEADER.size <= total:
        kind, length = _ICNS_CHUNK_HEADER.unpack_from(content, offset)
        if length < _ICNS_CHUNK_HEADER.size or offset + length > total:
            raise ValueError("macOS icon file is truncated")
        if kind in _ICNS_PIXEL_SIZES:
            sizes.add(_ICNS_PIXEL_SIZES[kind])
        offset += length
    return frozenset(sizes)


def _require_sizes(path: Path, found: AbstractSet[int], required: AbstractSet[int]) -> None:
    missing = sorted(required - found)
    if missing:
        raise ValueError(f"app icon {path} has no image at {missing} px; run: make console_icon")


def require_console_icon(repo_root: Path, platform: str) -> Path:
    """Return the icon file for ``platform``, or raise if it is missing or incomplete."""
    if platform == "darwin":
        path, read_sizes, required = (
            repo_root / MACOS_ICON_RELATIVE,
            icns_pixel_sizes,
            MACOS_ICON_SIZES,
        )
    else:
        path, read_sizes, required = (
            repo_root / WINDOWS_ICON_RELATIVE,
            ico_pixel_sizes,
            WINDOWS_ICON_SIZES,
        )
    if not path.is_file():
        raise FileNotFoundError(f"app icon is missing: {path}; run: make console_icon")
    _require_sizes(path, read_sizes(path.read_bytes()), required)
    return path
