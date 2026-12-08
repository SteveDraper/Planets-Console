"""The solved outcome of one accelerated inference segment."""

from __future__ import annotations

from dataclasses import dataclass

from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceProblem,
    InferenceResult,
)
from api.concepts.accelerated_scoreboard_split import AcceleratedInferenceSegment


@dataclass(frozen=True)
class AcceleratedSegmentResult:
    """Policy-ladder outcome for one accelerated inference segment."""

    segment: AcceleratedInferenceSegment
    observation: InferenceObservation
    result: InferenceResult
    catalog: ActionCatalog | None
    problem: InferenceProblem | None
    policy_steps_attempted: list[str]
    step_diagnostics: list[dict[str, object]]
    payload: dict[str, object] | None = None
