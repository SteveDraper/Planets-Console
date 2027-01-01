"""A place where a test holds a worker thread until it releases it."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

HOLD_SECONDS = 5.0


@dataclass(frozen=True)
class WorkerGate:
    """Where a worker waits: ``held`` is set once it waits, ``release`` lets it go.

    The worker goes on by itself after ``hold_seconds``.
    """

    held: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    hold_seconds: float = HOLD_SECONDS

    def hold(self) -> None:
        self.held.set()
        self.release.wait(timeout=self.hold_seconds)
