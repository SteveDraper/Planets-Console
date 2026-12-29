"""Hold the one compute worker at a scores ladder claim or tier step until the test releases it."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.scores import compute_orchestration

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


def tier_step_that_completes_the_ladder(
    first_step_gate: WorkerGate | None,
) -> Callable[..., None]:
    """A tier step that finishes the ladder in one step, held first at ``first_step_gate``."""
    step_calls: list[None] = []

    def tier_step(state: PolicyLadderState, *_args, **_kwargs) -> None:
        step_calls.append(None)
        if first_step_gate is not None and len(step_calls) == 1:
            first_step_gate.hold()
        state.policy_steps_attempted.append(state.policy_steps[state.next_step_index].id)
        state.next_step_index += 1
        state.ladder_complete = True

    return tier_step


def patch_tier_step_that_completes_the_ladder(
    monkeypatch: pytest.MonkeyPatch, first_step_gate: WorkerGate | None = None
) -> None:
    monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_row_runner.run_policy_ladder_tier_step",
        tier_step_that_completes_the_ladder(first_step_gate),
    )


def hold_first_ladder_claim(monkeypatch: pytest.MonkeyPatch, gate: WorkerGate) -> None:
    """Hold the first ladder claim at ``gate``; it then claims with the runs registered by then."""
    real_claim = compute_orchestration.claim_tier_ladder
    claim_calls: list[None] = []

    def held_claim(*args, **kwargs):
        claim_calls.append(None)
        if len(claim_calls) == 1:
            gate.hold()
        return real_claim(*args, **kwargs)

    monkeypatch.setattr(compute_orchestration, "claim_tier_ladder", held_claim)
