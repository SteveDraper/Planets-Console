"""Worktree data setup: the clone script, the git hook, its installer and the session hook."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SETUP_FILES = (
    "scripts/setup_worktree.sh",
    "scripts/install_git_hooks.sh",
    "scripts/git_hooks/post-checkout",
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell scripts")


def run(
    *command: str | Path, cwd: Path, check: bool = True, **environment: str
) -> subprocess.CompletedProcess[str]:
    inherited = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    return subprocess.run(
        [str(part) for part in command],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
        env=inherited | {"GIT_CONFIG_GLOBAL": os.devnull} | environment,
    )


def supports_cloning(directory: Path) -> bool:
    if sys.platform == "darwin":
        return True
    source = directory / "clone-probe"
    source.write_text("probe")
    command = ["cp", "--reflink=always", str(source), str(directory / "clone-probe-copy")]
    return subprocess.run(command, capture_output=True).returncode == 0


@pytest.fixture
def main_checkout(tmp_path: Path) -> Path:
    checkout = tmp_path / "main"
    for name in SETUP_FILES:
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / name, checkout / name)
    shutil.copy2(REPO_ROOT / ".gitignore", checkout / ".gitignore")
    run("git", "init", "-q", cwd=checkout)
    run("git", "add", ".", cwd=checkout)
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    run("git", *identity, "commit", "-qm", "Initial", cwd=checkout)
    (checkout / ".data" / "games").mkdir(parents=True)
    (checkout / ".data" / "games" / "info.json").write_text("original")
    return checkout


@pytest.fixture
def cloning_main_checkout(main_checkout: Path) -> Path:
    if not supports_cloning(main_checkout.parent):
        pytest.skip("filesystem has no copy-on-write clones")
    return main_checkout


@pytest.fixture
def failing_cp_path(tmp_path: Path) -> str:
    """A PATH whose ``cp`` writes part of the store and then fails."""
    directory = tmp_path / "failing-bin"
    directory.mkdir()
    fake_cp = directory / "cp"
    fake_cp.write_text('#!/bin/sh\nfor target; do :; done\necho partial > "$target/a"\nexit 1\n')
    fake_cp.chmod(0o755)
    return f"{directory}{os.pathsep}{os.environ['PATH']}"


def add_worktree(checkout: Path, **environment: str) -> Path:
    worktree = checkout.parent / "worktree"
    run("git", "worktree", "add", "-q", worktree, "-b", "ticket", cwd=checkout, **environment)
    return worktree


def stored_info(checkout: Path) -> Path:
    return checkout / ".data" / "games" / "info.json"


def test_new_worktree_gets_an_isolated_store(cloning_main_checkout: Path):
    run("scripts/install_git_hooks.sh", cwd=cloning_main_checkout)
    worktree = add_worktree(cloning_main_checkout)

    assert stored_info(worktree).read_text() == "original"
    stored_info(worktree).write_text("changed")
    assert stored_info(cloning_main_checkout).read_text() == "original"
    assert run("git", "status", "--short", cwd=worktree).stdout == ""


def test_branch_switch_and_second_setup_keep_the_worktree_store(cloning_main_checkout: Path):
    run("scripts/install_git_hooks.sh", cwd=cloning_main_checkout)
    worktree = add_worktree(cloning_main_checkout)
    stored_info(worktree).write_text("changed")

    run("git", "checkout", "-q", "-b", "other", cwd=worktree)
    run("scripts/setup_worktree.sh", cwd=worktree)

    assert stored_info(worktree).read_text() == "changed"


def test_symlinked_main_store_is_cloned_not_shared(cloning_main_checkout: Path):
    store = cloning_main_checkout / ".data"
    store.rename(cloning_main_checkout.parent / "store")
    store.symlink_to(cloning_main_checkout.parent / "store")
    worktree = add_worktree(cloning_main_checkout)

    run("scripts/setup_worktree.sh", cwd=worktree)

    assert not (worktree / ".data").is_symlink()
    assert stored_info(worktree).read_text() == "original"


def test_setup_leaves_the_main_checkout_alone(main_checkout: Path):
    shutil.rmtree(main_checkout / ".data")
    run("scripts/setup_worktree.sh", cwd=main_checkout)
    assert not (main_checkout / ".data").exists()


def test_setup_without_a_main_store_does_nothing(main_checkout: Path):
    shutil.rmtree(main_checkout / ".data")
    worktree = add_worktree(main_checkout)
    run("scripts/setup_worktree.sh", cwd=worktree)
    assert not (worktree / ".data").exists()


def test_failed_clone_reports_and_leaves_nothing_behind(main_checkout: Path, failing_cp_path: str):
    worktree = add_worktree(main_checkout)

    completed = run("scripts/setup_worktree.sh", cwd=worktree, check=False, PATH=failing_cp_path)

    assert completed.returncode == 1
    assert "has no .data" in completed.stderr
    assert list(worktree.glob(".data*")) == []


def test_failed_clone_does_not_fail_worktree_creation(main_checkout: Path, failing_cp_path: str):
    run("scripts/install_git_hooks.sh", cwd=main_checkout)
    worktree = add_worktree(main_checkout, PATH=failing_cp_path)
    assert (worktree / ".gitignore").is_file()
    assert not (worktree / ".data").exists()


def test_installer_updates_its_own_hook_but_not_a_foreign_one(main_checkout: Path):
    installed_hook = main_checkout / ".git" / "hooks" / "post-checkout"
    run("scripts/install_git_hooks.sh", cwd=main_checkout)
    run("scripts/install_git_hooks.sh", cwd=main_checkout)
    assert os.access(installed_hook, os.X_OK)

    installed_hook.write_text("#!/bin/sh\necho custom\n")
    completed = run("scripts/install_git_hooks.sh", cwd=main_checkout, check=False)

    assert completed.returncode == 1
    assert "echo custom" in installed_hook.read_text()


@pytest.mark.skipif(shutil.which("jq") is None, reason="session hook needs jq")
def test_session_start_hook_sets_up_the_session_directory(cloning_main_checkout: Path):
    settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
    command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    worktree = add_worktree(cloning_main_checkout)

    subprocess.run(
        ["sh", "-c", command],
        cwd=cloning_main_checkout,
        check=True,
        input=json.dumps({"cwd": str(worktree)}),
        text=True,
        env=os.environ | {"CLAUDE_PROJECT_DIR": str(cloning_main_checkout)},
    )

    assert stored_info(worktree).read_text() == "original"
