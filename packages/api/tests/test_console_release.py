"""Release version parsing and ordering, tag rule, and installer asset names."""

from __future__ import annotations

import pytest
from api.console_release import (
    ConsolePlatform,
    SemVer,
    installer_asset_name,
    parse_semver,
    release_tag,
    version_from_release_tag,
)


@pytest.mark.parametrize(
    ("raw", "version"), [("0.1.0", SemVer(0, 1, 0)), ("1.2.3", SemVer(1, 2, 3))]
)
def test_parse_semver_round_trips(raw, version):
    assert parse_semver(raw) == version
    assert str(version) == raw


@pytest.mark.parametrize("raw", ["", "0.1", "0.1.0.0", "v0.1.0", "0.1.0-rc1", "0.-1.0"])
def test_parse_semver_requires_major_minor_revision(raw):
    with pytest.raises(ValueError, match="major.minor.revision"):
        parse_semver(raw)


def test_versions_order_numerically_by_major_then_minor_then_revision():
    assert SemVer(0, 1, 9) < SemVer(0, 1, 12) < SemVer(0, 2, 0) < SemVer(1, 0, 0)


def test_release_tag_round_trips():
    version = SemVer(0, 1, 12)
    assert release_tag(version) == "v0.1.12"
    assert version_from_release_tag("v0.1.12") == version


@pytest.mark.parametrize(
    "tag", ["", "main", "0.1.12", "vv0.1.12", "v0.1", "v0.1.12-rc1", "v0.01.12"]
)
def test_version_from_release_tag_rejects_a_tag_no_version_produces(tag):
    with pytest.raises(ValueError):
        version_from_release_tag(tag)


@pytest.mark.parametrize(
    ("platform", "asset_name"),
    [
        (ConsolePlatform.MACOS_ARM64, "Planets-Console-0.1.0-macos-arm64.dmg"),
        (ConsolePlatform.WINDOWS_X64, "Planets-Console-0.1.0-windows-x64-setup.exe"),
    ],
)
def test_installer_asset_name(platform, asset_name):
    assert installer_asset_name(SemVer(0, 1, 0), platform) == asset_name
