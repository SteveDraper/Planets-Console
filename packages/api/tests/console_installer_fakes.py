"""A ``ConsoleInstaller`` whose steps a test can hold or make fail, working on real folders."""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from api.console_installer import EarlierUpdates
from api.console_release import SemVer

from tests.worker_gate import WorkerGate

_WORKSPACE_PREFIX = "workspace-"


@dataclass
class FakeStep:
    """One step of the fake: waits at ``gate``, then raises ``error``, when they are set."""

    gate: WorkerGate | None = None
    error: Exception | None = None
    call_count: int = 0

    def run(self) -> None:
        self.call_count += 1
        # Read before waiting, so that a test can change the step for the next caller.
        gate, error = self.gate, self.error
        if gate is not None:
            gate.hold()
        if error is not None:
            raise error


@dataclass(frozen=True)
class FakePreparedConsoleUpdate:
    restart_step: FakeStep

    def restart(self) -> None:
        self.restart_step.run()


@dataclass
class FakeConsoleInstaller:
    """Workspaces are folders in ``app_folder``; each step is a ``FakeStep``."""

    app_folder: Path
    open_step: FakeStep = field(default_factory=FakeStep)
    prepare_step: FakeStep = field(default_factory=FakeStep)
    restart_step: FakeStep = field(default_factory=FakeStep)
    discard_step: FakeStep = field(default_factory=FakeStep)
    prepared_files: list[tuple[str, bytes, SemVer]] = field(default_factory=list)
    """Name, content and version of each installer file given to ``prepare``."""

    def open_workspace(self) -> Path:
        self.open_step.run()
        return Path(tempfile.mkdtemp(prefix=_WORKSPACE_PREFIX, dir=self.app_folder))

    def prepare(
        self, installer_file: Path, version: SemVer, workspace: Path
    ) -> FakePreparedConsoleUpdate:
        self.prepared_files.append((installer_file.name, installer_file.read_bytes(), version))
        self.prepare_step.run()
        (workspace / "staged-app").mkdir()
        return FakePreparedConsoleUpdate(self.restart_step)

    def earlier_updates(self) -> EarlierUpdates:
        return EarlierUpdates(tuple(sorted(self.app_folder.glob(f"{_WORKSPACE_PREFIX}*"))))

    def discard_workspace(self, workspace: Path) -> None:
        self.discard_step.run()
        shutil.rmtree(workspace)
