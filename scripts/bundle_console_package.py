"""PyInstaller collect policy and bundler for the v1 console package.

Freeze from the process host entry import graph. Bundled datas are the prebuilt
SPA, runtime ``assets/analytics``, and a one-line version sidecar -- not the git
tree, tests, or scripts.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import MutableMapping
from dataclasses import dataclass
from pathlib import Path

from console_icon import require_console_icon

REPO_ROOT = Path(__file__).resolve().parents[1]
_SERVER_SRC = REPO_ROOT / "packages" / "server"
if str(_SERVER_SRC) not in sys.path:
    sys.path.insert(0, str(_SERVER_SRC))

ENTRY_RELATIVE = Path("packages") / "server" / "server" / "process_host_entry.py"
SPA_DIST_RELATIVE = Path("packages") / "frontend" / "dist"
ANALYTICS_ASSETS_RELATIVE = Path("assets") / "analytics"
BUNDLE_NAME = "Planets Console"
DIST_DIR_RELATIVE = Path("dist") / "console-package"
WORK_DIR_RELATIVE = Path("build") / "console-package"
MACOSX_DEPLOYMENT_TARGET = "11"
# PyInstaller Analysis datas dest is a directory. "." puts the sidecar file at
# ``sys._MEIPASS / VERSION_SIDECAR_NAME`` (a dest equal to the filename nests it).
FROZEN_ROOT_DATAS_DEST = "."

# Uvicorn factory / protocol loaders are string-imported. OR-Tools SAT is lazy
# relative to the process host module graph.
HIDDENIMPORTS = (
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan.on",
    "ortools.sat.python.cp_model",
)

# Do not collect_all() in a way that pulls tests. Exclude pytest explicitly.
EXCLUDES = (
    "pytest",
    "_pytest",
    "py.test",
)

FORBIDDEN_BUNDLE_SUBSTRINGS = (
    "/tests/",
    "\\tests\\",
    "/api_test_support/",
    "\\api_test_support\\",
    "/scripts/",
    "\\scripts\\",
    "/docs/",
    "\\docs\\",
    "/node_modules/",
    "\\node_modules\\",
    "/packages/frontend/src/",
    "\\packages\\frontend\\src\\",
)


@dataclass(frozen=True)
class CollectPolicy:
    """Datas and analysis flags for the console package bundler."""

    entry: Path
    datas: tuple[tuple[str, str], ...]
    hiddenimports: tuple[str, ...]
    excludes: tuple[str, ...]
    name: str
    bundle_identifier: str
    display_name: str
    version: str
    app_user_model_id: str


def collect_policy(repo_root: Path = REPO_ROOT) -> CollectPolicy:
    """Return the runtime-only collect policy. Does not import PyInstaller."""
    from server.package_identity import (
        APP_USER_MODEL_ID,
        CFBUNDLE_IDENTIFIER,
        CONSOLE_PACKAGE_DISPLAY_NAME,
        VERSION_SIDECAR_NAME,
        version_from_pyproject,
        write_version_sidecar,
    )

    spa = repo_root / SPA_DIST_RELATIVE
    assets = repo_root / ANALYTICS_ASSETS_RELATIVE
    entry = repo_root / ENTRY_RELATIVE
    version = version_from_pyproject(repo_root)
    sidecar = repo_root / WORK_DIR_RELATIVE / VERSION_SIDECAR_NAME
    write_version_sidecar(sidecar, version)
    datas = (
        (str(spa), str(SPA_DIST_RELATIVE).replace("\\", "/")),
        (str(assets), str(ANALYTICS_ASSETS_RELATIVE).replace("\\", "/")),
        (str(sidecar), FROZEN_ROOT_DATAS_DEST),
    )
    return CollectPolicy(
        entry=entry,
        datas=datas,
        hiddenimports=HIDDENIMPORTS,
        excludes=EXCLUDES,
        name=CONSOLE_PACKAGE_DISPLAY_NAME,
        bundle_identifier=CFBUNDLE_IDENTIFIER,
        display_name=CONSOLE_PACKAGE_DISPLAY_NAME,
        version=version,
        app_user_model_id=APP_USER_MODEL_ID,
    )


def assert_collect_policy_runtime_only(policy: CollectPolicy) -> None:
    """Reject datas that would ship tests, docs, scripts, or frontend sources."""
    for source, dest in policy.datas:
        combined = f"{source}::{dest}"
        for fragment in FORBIDDEN_BUNDLE_SUBSTRINGS:
            if fragment in combined:
                raise ValueError(f"collect policy must not ship {fragment!r}; got {combined!r}")
        dest_norm = dest.replace("\\", "/")
        if dest_norm.endswith("tests") or "/tests/" in f"/{dest_norm}/":
            raise ValueError(f"collect policy must not dest-copy tests: {dest!r}")
    if "pytest" not in policy.excludes:
        raise ValueError("collect policy must exclude pytest")


def macos_info_plist(policy: CollectPolicy) -> dict[str, object]:
    """Info.plist keys for the windowed ``.app`` (version is full pyproject, not ``0.1``)."""
    return {
        "CFBundleName": policy.display_name,
        "CFBundleDisplayName": policy.display_name,
        "CFBundleIdentifier": policy.bundle_identifier,
        "CFBundleShortVersionString": policy.version,
        "CFBundleVersion": policy.version,
        "CFBundleGetInfoString": f"{policy.display_name} {policy.version}",
        "NSHighResolutionCapable": True,
        "NSSupportsSuddenTermination": False,
        "LSBackgroundOnly": False,
    }


def analysis_binaries() -> list:
    """Native libs PyInstaller will not infer from Python imports alone."""
    from PyInstaller.utils.hooks import collect_dynamic_libs

    binaries: list = []
    binaries += collect_dynamic_libs("ortools")
    binaries += collect_dynamic_libs("numpy")
    return binaries


def pyinstaller_args(repo_root: Path) -> list[str]:
    """CLI args for ``PyInstaller.__main__.run`` using the committed spec."""
    spec = Path(__file__).resolve().parent / "console_package.spec"
    dist = repo_root / DIST_DIR_RELATIVE
    work = repo_root / WORK_DIR_RELATIVE
    return [
        "--noconfirm",
        "--clean",
        f"--distpath={dist}",
        f"--workpath={work}",
        str(spec),
    ]


def ensure_macos_deployment_target(environ: MutableMapping[str, str] | None = None) -> None:
    """Pin the Mac freeze floor to macOS 11 (``macosx_11_0`` wheels)."""
    env = os.environ if environ is None else environ
    if sys.platform == "darwin":
        env["MACOSX_DEPLOYMENT_TARGET"] = MACOSX_DEPLOYMENT_TARGET


def validate_inputs(repo_root: Path, policy: CollectPolicy) -> None:
    assert_collect_policy_runtime_only(policy)
    if not policy.entry.is_file():
        raise FileNotFoundError(f"process host entry is missing: {policy.entry}")
    spa = repo_root / SPA_DIST_RELATIVE
    if not spa.is_dir() or not (spa / "index.html").is_file():
        raise FileNotFoundError(
            f"prebuilt SPA is missing at {spa}; run: cd packages/frontend && npm run build"
        )
    assets = repo_root / ANALYTICS_ASSETS_RELATIVE
    if not assets.is_dir():
        raise FileNotFoundError(f"analytics assets are missing: {assets}")
    require_console_icon(repo_root, sys.platform)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bundle the v1 console package with PyInstaller onedir --windowed."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Workspace root (default: parent of scripts/).",
    )
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    policy = collect_policy(repo_root)
    validate_inputs(repo_root, policy)
    ensure_macos_deployment_target()
    try:
        import PyInstaller.__main__
    except ImportError:
        print(
            "PyInstaller is required: uv sync --extra package",
            file=sys.stderr,
        )
        return 2
    PyInstaller.__main__.run(pyinstaller_args(repo_root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
