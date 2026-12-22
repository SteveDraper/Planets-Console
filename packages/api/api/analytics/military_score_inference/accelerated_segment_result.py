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
    """Policy-ladder outcome for one accelerated inference segment.

    A segment refused before any catalog was built is an outcome like any other:
    its ``catalog`` and ``problem`` are None and its ``result`` carries the refusal.
    """

    segment: AcceleratedInferenceSegment
    observation: InferenceObservation
    result: InferenceResult
    catalog: ActionCatalog | None
    problem: InferenceProblem | None
    policy_steps_attempted: list[str]
    step_diagnostics: list[dict[str, object]]
