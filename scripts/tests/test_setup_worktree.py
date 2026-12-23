"""Worktree data setup: the clone script, the git hook and the session hook."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SETUP_FILES = ("scripts/setup_worktree.sh", "scripts/git_hooks/post-checkout")

# Stands in for a filesystem with clones: drops the clone flag and copies.
COPYING_CP = """#!/bin/sh
for argument; do
  shift
  case "$argument" in
    --reflink=always) ;;
    -cR) set -- "$@" -R ;;
    *) set -- "$@" "$argument" ;;
  esac
done
exec /bin/cp "$@"
"""

# Writes part of the store and then fails.
FAILING_CP = """#!/bin/sh
for target; do :; done
echo partial > "$target/a"
exit 1
"""

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell scripts")


def run(
    *command: str | Path,
    cwd: Path,
    check: bool = True,
    standard_input: str | None = None,
    **environment: str,
) -> subprocess.CompletedProcess[str]:
    inherited = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    return subprocess.run(
        [str(part) for part in command],
        cwd=cwd,
        check=check,
        input=standard_input,
        capture_output=True,
        text=True,
        env=inherited | {"GIT_CONFIG_GLOBAL": os.devnull} | environment,
    )


def use_command(name: str, script: str, directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory.mkdir()
    (directory / name).write_text(script)
    (directory / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def copying_cp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_command("cp", COPYING_CP, tmp_path / "copying-bin", monkeypatch)


@pytest.fixture
def failing_cp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_command("cp", FAILING_CP, tmp_path / "failing-bin", monkeypatch)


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


def install_hooks(checkout: Path) -> None:
    run("make", "-f", REPO_ROOT / "Makefile", "install_git_hooks", cwd=checkout)


def add_worktree(checkout: Path) -> Path:
    worktree = checkout.parent / "worktree"
    run("git", "worktree", "add", "-q", worktree, "-b", "ticket", cwd=checkout)
    return worktree


def set_up(checkout: Path, check: bool = True) -> subprocess.CompletedProcess[str]:
    return run("scripts/setup_worktree.sh", cwd=checkout, check=check)


def stored_info(checkout: Path) -> Path:
    return checkout / ".data" / "games" / "info.json"


def test_real_clone_is_isolated_from_the_main_store(main_checkout: Path):
    worktree = add_worktree(main_checkout)
    completed = set_up(worktree, check=False)
    if completed.returncode != 0:
        assert sys.platform != "darwin", completed.stderr
        pytest.skip("filesystem has no copy-on-write clones")

    stored_info(worktree).write_text("changed")

    assert stored_info(main_checkout).read_text() == "original"


@pytest.mark.usefixtures("copying_cp")
def test_git_hook_sets_up_a_new_worktree(main_checkout: Path):
    install_hooks(main_checkout)
    worktree = add_worktree(main_checkout)

    assert stored_info(worktree).read_text() == "original"
    assert run("git", "status", "--short", cwd=worktree).stdout == ""


@pytest.mark.usefixtures("copying_cp")
def test_branch_switch_and_second_setup_keep_the_worktree_store(main_checkout: Path):
    install_hooks(main_checkout)
    worktree = add_worktree(main_checkout)
    stored_info(worktree).write_text("changed")

    run("git", "checkout", "-q", "-b", "other", cwd=worktree)
    set_up(worktree)

    assert stored_info(worktree).read_text() == "changed"


@pytest.mark.usefixtures("copying_cp")
def test_symlinked_main_store_is_cloned_not_shared(main_checkout: Path):
    store = main_checkout / ".data"
    store.rename(main_checkout.parent / "store")
    store.symlink_to(main_checkout.parent / "store")
    worktree = add_worktree(main_checkout)

    set_up(worktree)

    assert not (worktree / ".data").is_symlink()
    assert stored_info(worktree).read_text() == "original"


@pytest.mark.skipif(sys.platform != "darwin", reason="guards the macOS cp -c fallback")
@pytest.mark.usefixtures("failing_cp")
def test_store_symlinked_to_another_volume_is_refused_before_copying(main_checkout: Path):
    shutil.rmtree(main_checkout / ".data")
    (main_checkout / ".data").symlink_to("/dev")
    worktree = add_worktree(main_checkout)

    completed = set_up(worktree, check=False)

    assert completed.returncode == 1
    assert "on another volume" in completed.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="guards the macOS cp -c fallback")
@pytest.mark.usefixtures("copying_cp")
def test_volume_without_clones_is_refused(
    main_checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # df -T apfs exits 1 for a path on any other filesystem.
    use_command("df", "#!/bin/sh\nexit 1\n", tmp_path / "non-apfs-bin", monkeypatch)
    worktree = add_worktree(main_checkout)

    completed = set_up(worktree, check=False)

    assert completed.returncode == 1
    assert "needs an APFS volume" in completed.stderr
    assert list(worktree.glob(".data*")) == []


@pytest.mark.usefixtures("copying_cp")
def test_setup_leaves_another_setups_partial_clone_alone(main_checkout: Path):
    worktree = add_worktree(main_checkout)
    (worktree / ".data.partial").mkdir()

    completed = set_up(worktree, check=False)

    assert completed.returncode == 1
    assert "another setup is running" in completed.stderr
    assert (worktree / ".data.partial").is_dir()
    assert not (worktree / ".data").exists()


@pytest.mark.skipif(
    sys.platform != "win32" and os.geteuid() == 0, reason="root ignores directory permissions"
)
def test_unwritable_worktree_is_not_reported_as_another_setup(main_checkout: Path):
    worktree = add_worktree(main_checkout)
    worktree.chmod(0o555)
    try:
        completed = set_up(worktree, check=False)
    finally:
        worktree.chmod(0o755)

    assert completed.returncode == 1
    assert "could not create" in completed.stderr
    assert "another setup" not in completed.stderr


def test_setup_leaves_the_main_checkout_alone(main_checkout: Path):
    shutil.rmtree(main_checkout / ".data")
    set_up(main_checkout)
    assert not (main_checkout / ".data").exists()


def test_setup_without_a_main_store_does_nothing(main_checkout: Path):
    shutil.rmtree(main_checkout / ".data")
    worktree = add_worktree(main_checkout)
    set_up(worktree)
    assert not (worktree / ".data").exists()


@pytest.mark.usefixtures("failing_cp")
def test_failed_clone_reports_and_leaves_nothing_behind(main_checkout: Path):
    worktree = add_worktree(main_checkout)

    completed = set_up(worktree, check=False)

    assert completed.returncode == 1
    assert "has no .data" in completed.stderr
    assert list(worktree.glob(".data*")) == []


@pytest.mark.usefixtures("failing_cp")
def test_failed_clone_does_not_fail_worktree_creation(main_checkout: Path):
    install_hooks(main_checkout)
    worktree = add_worktree(main_checkout)
    assert (worktree / ".gitignore").is_file()
    assert not (worktree / ".data").exists()


@pytest.mark.skipif(shutil.which("jq") is None, reason="session hook needs jq")
@pytest.mark.usefixtures("copying_cp")
def test_session_hook_sets_up_the_session_directory(main_checkout: Path):
    settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
    command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    worktree = add_worktree(main_checkout)

    session = json.dumps({"cwd": str(worktree / "scripts")})
    run("sh", "-c", command, cwd=main_checkout, standard_input=session)

    assert stored_info(worktree).read_text() == "original"
