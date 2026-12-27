"""A replacement clock for every module that times a scores inference search."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest
from api.analytics.military_score_inference import (
    degrade_aggregate_probe,
    near_best_structural_search,
    policy_ladder_tier_budget,
    policy_ladder_tier_finish,
    policy_ladder_tier_step,
    solver,
)

_TIMED_MODULES = (
    degrade_aggregate_probe,
    near_best_structural_search,
    policy_ladder_tier_budget,
    policy_ladder_tier_finish,
    policy_ladder_tier_step,
    solver,
)


def install_search_clock(monkeypatch: pytest.MonkeyPatch, monotonic: Callable[[], float]) -> None:
    """Make every search module read ``monotonic`` instead of the host's clock."""
    clock = SimpleNamespace(monotonic=monotonic)
    for module in _TIMED_MODULES:
        monkeypatch.setattr(module, "time", clock)
