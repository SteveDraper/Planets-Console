"""Installer wrappers and GitHub Release metadata for the console package."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import wrap_console_package as wrap
from api.console_release import SemVer
from bundle_console_package import BUNDLE_NAME, DIST_DIR_RELATIVE
from server.package_identity import (
    CONSOLE_PACKAGE_DISPLAY_NAME,
    INNO_APP_ID,
    WINDOWS_CONTENTS_DIRECTORY_PREFIX,
    version_from_pyproject,
    windows_contents_directory,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_ISS_PATH = REPO_ROOT / "scripts" / "console_package.iss"
_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "console-package-release.yml"


def test_release_metadata_names_version_tag_title_and_both_assets():
    assert wrap.release_metadata(SemVer(0, 1, 0)) == {
        "version": "0.1.0",
        "release_tag": "v0.1.0",
        "release_title": f"{CONSOLE_PACKAGE_DISPLAY_NAME} 0.1.0",
        "macos_dmg_asset": "Planets-Console-0.1.0-macos-arm64.dmg",
        "windows_setup_asset": "Planets-Console-0.1.0-windows-x64-setup.exe",
    }


def test_require_tag_matches_version_accepts_v_prefix_and_full_ref():
    version = SemVer(1, 2, 3)
    wrap.require_tag_matches_version("v1.2.3", version)
    wrap.require_tag_matches_version("refs/tags/v1.2.3", version)
    with pytest.raises(ValueError, match="v1.2.3"):
        wrap.require_tag_matches_version("v1.2.3-rc1", version)
    with pytest.raises(ValueError, match="v0.1.0"):
        wrap.require_tag_matches_version("v0.2.0", SemVer(0, 1, 0))
    with pytest.raises(ValueError, match="must equal"):
        wrap.require_tag_matches_version("main", version)


def test_emit_github_output_appends_key_value_lines(tmp_path):
    path = tmp_path / "github_output"
    path.write_text("preexisting=1\n", encoding="utf-8")
    wrap.emit_github_output(
        path, {"version": "0.1.0", "release_title": f"{CONSOLE_PACKAGE_DISPLAY_NAME} 0.1.0"}
    )
    text = path.read_text(encoding="utf-8")
    assert text.startswith("preexisting=1\n")
    assert "version=0.1.0\n" in text
    assert f"release_title={CONSOLE_PACKAGE_DISPLAY_NAME} 0.1.0\n" in text


def test_main_check_tag_matches_pyproject():
    version = version_from_pyproject(REPO_ROOT)
    assert wrap.main(["--repo-root", str(REPO_ROOT), "--check-tag", f"v{version}"]) == 0


def test_check_tag_runs_without_site_packages():
    """The release workflow runs this script with ``uv run --no-project``."""
    version = version_from_pyproject(REPO_ROOT)
    script = REPO_ROOT / "scripts" / "wrap_console_package.py"
    completed = subprocess.run(
        [sys.executable, "-I", "-S", str(script), "--check-tag", f"v{version}"],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_main_check_tag_mismatch_is_nonzero(capsys):
    rc = wrap.main(["--repo-root", str(REPO_ROOT), "--check-tag", "v9.9.9"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "v9.9.9" in err
    assert version_from_pyproject(REPO_ROOT) in err


def test_main_emit_github_output(tmp_path, monkeypatch):
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert wrap.main(["--repo-root", str(REPO_ROOT), "--emit-github-output"]) == 0
    text = output.read_text(encoding="utf-8")
    version = version_from_pyproject(REPO_ROOT)
    assert f"version={version}\n" in text
    assert f"release_tag=v{version}\n" in text
    assert f"release_title={CONSOLE_PACKAGE_DISPLAY_NAME} {version}\n" in text


def test_main_emit_github_output_requires_env(monkeypatch):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert wrap.main(["--repo-root", str(REPO_ROOT), "--emit-github-output"]) == 2


def test_stage_macos_dmg_root_copies_app_and_applications_symlink(tmp_path):
    app = tmp_path / "src" / "Planets Console.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_text("plist\n", encoding="utf-8")
    stage = tmp_path / "stage"
    wrap.stage_macos_dmg_root(app, stage)
    staged_app = stage / "Planets Console.app"
    assert (staged_app / "Contents" / "Info.plist").read_text(encoding="utf-8") == "plist\n"
    link = stage / "Applications"
    assert link.is_symlink()
    assert os.readlink(link) == "/Applications"
    wrap.stage_macos_dmg_root(app, stage)
    assert (stage / "Planets Console.app" / "Contents" / "Info.plist").is_file()


def test_hdiutil_create_args_are_udzo_with_planets_console_volume(tmp_path):
    src = tmp_path / "stage"
    dmg = tmp_path / "Planets-Console-0.1.0-macos-arm64.dmg"
    args = wrap.hdiutil_create_args(CONSOLE_PACKAGE_DISPLAY_NAME, src, dmg)
    assert args[0] == "hdiutil"
    assert args[1] == "create"
    assert "-volname" in args
    assert args[args.index("-volname") + 1] == CONSOLE_PACKAGE_DISPLAY_NAME
    assert "-format" in args
    assert args[args.index("-format") + 1] == "UDZO"
    assert "-ov" in args
    assert "-srcfolder" in args
    assert args[args.index("-srcfolder") + 1] == str(src)
    assert args[-1] == str(dmg)


def test_macos_and_windows_bundler_output_paths():
    assert wrap.macos_app_path(REPO_ROOT) == REPO_ROOT / DIST_DIR_RELATIVE / f"{BUNDLE_NAME}.app"
    assert wrap.windows_onedir_path(REPO_ROOT) == REPO_ROOT / DIST_DIR_RELATIVE / BUNDLE_NAME
    exe = wrap.windows_onedir_path(REPO_ROOT) / f"{BUNDLE_NAME}.exe"
    assert exe.name == f"{BUNDLE_NAME}.exe"


def test_inno_script_is_per_user_start_menu_no_desktop():
    text = _ISS_PATH.read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in text
    assert r"DefaultDirName={localappdata}\Programs\{#MyAppName}" in text
    assert "#ifndef MyAppName" in text
    assert "#ifndef MyAppExeName" in text
    assert "#ifndef MyAppId" in text
    assert "#error MyAppName must be defined (ISCC /DMyAppName=...)" in text
    assert "#error MyAppExeName must be defined (ISCC /DMyAppExeName=...)" in text
    assert "#error MyAppId must be defined (ISCC /DMyAppId=...)" in text
    assert "#error MyAppIcon must be defined (ISCC /DMyAppIcon=...)" in text
    assert "SetupIconFile={#MyAppIcon}" in text
    assert "AppId={#MyAppId}" in text
    assert CONSOLE_PACKAGE_DISPLAY_NAME not in text
    assert INNO_APP_ID not in text
    assert INNO_APP_ID.removeprefix("{").removesuffix("}") not in text
    assert r'#define ShortcutPath "{autoprograms}\" + MyAppName' in text
    assert "autodesktop" not in text.lower()
    assert "desktopicon" not in text.lower()
    assert "[Dirs]" not in text
    assert "[Files]" in text
    assert "{app}" in text


def _inno_section_entries(text: str, name: str) -> list[str]:
    body = text.split(f"[{name}]\n", 1)[1].split("\n[", 1)[0]
    return [line for line in body.splitlines() if line and not line.startswith(";")]


def test_inno_script_deletes_only_inside_the_app_folder():
    text = _ISS_PATH.read_text(encoding="utf-8")
    assert _inno_section_entries(text, "UninstallDelete") == [
        r'Type: files; Name: "{app}\{#MyAppExeName}"',
        r'Type: files; Name: "{app}\{#NewExeName}"',
        r'Type: files; Name: "{#ShortcutPath}.lnk"',
        r'Type: filesandordirs; Name: "{app}\{#MyContentsPrefix}*"',
        r'Type: dirifempty; Name: "{app}"',
    ]
    assert "[InstallDelete]" not in text
    code = text.split("[Code]", 1)[1]
    assert code.count("DelTree(") == 1
    assert r"DelTree(ExpandConstant('{app}\') + Found.Name" in code
    assert r"FindFirst(ExpandConstant('{app}\{#MyContentsPrefix}*')" in code
    assert "DeleteFile(" not in code


def test_windows_contents_directory_starts_with_the_prefix_that_setup_deletes():
    assert windows_contents_directory("0.1.14") == f"{WINDOWS_CONTENTS_DIRECTORY_PREFIX}-0.1.14"


def test_windows_onedir_layout_is_one_exe_and_its_program_folder(tmp_path):
    version = SemVer(0, 1, 14)
    (tmp_path / f"{BUNDLE_NAME}.exe").touch()
    (tmp_path / "_internal-0.1.14").mkdir()
    wrap.require_windows_onedir_layout(tmp_path, version)
    (tmp_path / "extra.dll").touch()
    with pytest.raises(ValueError, match="extra.dll"):
        wrap.require_windows_onedir_layout(tmp_path, version)


def test_iscc_compile_args_pass_defines(tmp_path):
    iscc = tmp_path / "ISCC.exe"
    iss = _ISS_PATH
    source = tmp_path / "Planets Console"
    output = tmp_path / "out"
    icon = tmp_path / "planets-console.ico"
    args = wrap.iscc_compile_args(
        iscc,
        iss,
        version=SemVer(0, 1, 0),
        icon=icon,
        source_dir=source,
        output_dir=output,
        output_base_filename="Planets-Console-0.1.0-windows-x64-setup",
    )
    assert args[0] == str(iscc)
    assert "/DMyAppVersion=0.1.0" in args
    assert f"/DMyAppName={CONSOLE_PACKAGE_DISPLAY_NAME}" in args
    assert f"/DMyAppExeName={BUNDLE_NAME}.exe" in args
    assert f"/DMyAppId={{{INNO_APP_ID}" in args
    assert f"/DMyAppIcon={icon}" in args
    assert "/DMyContentsDirectory=_internal-0.1.0" in args
    assert "/DMyContentsPrefix=_internal" in args
    assert f"/DSourceDir={source}" in args
    assert f"/DOutputDir={output}" in args
    assert "/DOutputBaseFilename=Planets-Console-0.1.0-windows-x64-setup" in args
    assert args[-1] == str(iss)


def test_wrap_console_package_rejects_unsupported_platform():
    with pytest.raises(RuntimeError, match="linux"):
        wrap.wrap_console_package(REPO_ROOT, SemVer(0, 1, 0), platform="linux")


def test_release_workflow_pinned_runners_tag_and_dispatch():
    text = _WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "macos-latest" not in text
    assert "windows-latest" not in text
    assert "os: macos-15" in text
    assert "os: windows-2025" in text
    assert "runs-on: ${{ matrix.os }}" in text
    for host_tests in ("run: make test_macos_host", "run: make test_windows"):
        assert text.index(host_tests) < text.index("scripts/bundle_console_package.py")
    on_start = text.find("\non:\n")
    assert on_start >= 0
    on_rest = text[on_start + 1 :]
    on_end = on_rest.find("\npermissions:")
    if on_end < 0:
        on_end = on_rest.find("\njobs:")
    on_block = on_rest[:on_end]
    assert "workflow_dispatch:" in on_block
    assert '"v*.*.*"' in on_block
    assert "release:" not in on_block
    assert "types: [published]" not in text
    assert 'MACOSX_DEPLOYMENT_TARGET: "11"' in text
    assert "gh release create" in text
    assert "gh release upload" in text
    assert "--clobber" in text
    assert "needs.prepare.outputs.release_title" in text
    assert (
        "      - name: Refuse git ref that does not match pyproject version\n"
        "        run: uv run --python 3.14 --no-project python "
        'scripts/wrap_console_package.py --check-tag "${{ github.ref_name }}"\n'
    ) in text
    assert "github.ref_type" not in text
    assert (
        "uv run --python 3.14 --no-project python "
        "scripts/wrap_console_package.py --emit-github-output"
    ) in text
    assert "uv run python scripts/bundle_console_package.py" in text
    assert "uv run python scripts/wrap_console_package.py" in text
    assert "npm run build" in text
    assert "if-no-files-found: error" in text
