"""Console package release versions, Git tags, and GitHub Release asset names.

Standard library only, with no imports from ``api``: the release workflow loads
this module in an interpreter that has no third-party packages installed.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

_ASSET_NAME_PREFIX = "Planets-Console"


@dataclass(frozen=True, order=True)
class SemVer:
    major: int
    minor: int
    revision: int

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.revision}"


def parse_semver(raw: str) -> SemVer:
    """Parse ``major.minor.revision`` with non-negative integers and no suffix."""
    parts = raw.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(
            f"version {raw!r} must be major.minor.revision (non-negative integers, no suffix)"
        )
    return SemVer(int(parts[0]), int(parts[1]), int(parts[2]))


def release_tag(version: SemVer) -> str:
    return f"v{version}"


def version_from_release_tag(tag: str) -> SemVer:
    """Return the version whose ``release_tag`` is exactly ``tag``."""
    version = parse_semver(tag.removeprefix("v"))
    if release_tag(version) != tag:
        raise ValueError(f"release tag {tag!r} must equal {release_tag(version)!r}")
    return version


class ConsolePlatform(StrEnum):
    """Operating system and processor that a console package is built for."""

    MACOS_ARM64 = "macos-arm64"
    WINDOWS_X64 = "windows-x64"


_INSTALLER_SUFFIX = {
    ConsolePlatform.MACOS_ARM64: ".dmg",
    ConsolePlatform.WINDOWS_X64: "-setup.exe",
}


def installer_asset_name(version: SemVer, platform: ConsolePlatform) -> str:
    return f"{_ASSET_NAME_PREFIX}-{version}-{platform}{_INSTALLER_SUFFIX[platform]}"
