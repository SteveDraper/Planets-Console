"""Accelerated segment orchestrations for tests that drive segment ladders.

The split solves an accel window segment, then the reported host turn segment.
"""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference import analytic
from api.analytics.military_score_inference.accelerated_segment_result import (
    AcceleratedSegmentResult,
)
from api.analytics.military_score_inference.actions import ActionCatalog, build_inference_problem
from api.analytics.military_score_inference.inference_path import (
    AcceleratedBackfillPath,
    AcceleratedSplitPath,
)
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
)
from api.analytics.military_score_inference.inference_target import AcceleratedBackfillSource
from api.analytics.military_score_inference.models import InferenceResult
from api.concepts.accelerated_scoreboard_split import (
    ACCEL_WINDOW_SEGMENT_ID,
    REPORTED_HOST_TURN_SEGMENT_ID,
    AcceleratedInferenceSegment,
)
from api.concepts.scoreboard_deltas import ReportedScoreboardDeltas, ScoreboardDeltaSource
from api.models.game import TurnInfo
from api.models.player import Score

from tests.fixtures.military_score_inference import _observation

_SPLIT_ROW_DELTAS = ReportedScoreboardDeltas(
    military_delta_2x=0,
    warship_delta=0,
    freighter_delta=0,
    priority_point_delta=0,
    planet_delta=0,
    starbase_delta=0,
    delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
)

TWO_SEGMENTS = (
    AcceleratedInferenceSegment(
        segment_id=ACCEL_WINDOW_SEGMENT_ID,
        host_turn=1,
        military_delta_2x=110,
        warship_delta=0,
        freighter_delta=1,
        priority_point_delta=0,
    ),
    AcceleratedInferenceSegment(
        segment_id=REPORTED_HOST_TURN_SEGMENT_ID,
        host_turn=2,
        military_delta_2x=20,
        warship_delta=1,
        freighter_delta=0,
        priority_point_delta=0,
    ),
)


def split_orchestration(
    turn: TurnInfo,
    score: Score,
    segments: tuple[AcceleratedInferenceSegment, ...],
) -> InferenceStreamOrchestration:
    """A split orchestration over ``segments`` for ``score`` on ``turn``, none solved yet."""
    return InferenceStreamOrchestration(
        path=AcceleratedSplitPath(_SPLIT_ROW_DELTAS, segments),
        row_score=score,
        row_turn=turn,
    )


def accelerated_split_orchestration(turn, score: Score) -> InferenceStreamOrchestration:
    """Two segments for ``score`` on ``turn``, with neither solved yet."""
    return split_orchestration(turn, score, TWO_SEGMENTS)


def backfill_orchestration(
    turn: TurnInfo,
    score: Score,
    source: AcceleratedBackfillSource,
    *,
    target_host_turn: int,
) -> InferenceStreamOrchestration:
    """A backfill orchestration for ``score`` solving ``source``'s segments."""
    target_segment = next(
        segment for segment in source.segments if segment.host_turn == target_host_turn
    )
    return InferenceStreamOrchestration(
        path=AcceleratedBackfillPath(source=source, target_segment=target_segment),
        row_score=score,
        row_turn=turn,
    )


def solved_segment(
    segment: AcceleratedInferenceSegment, result: InferenceResult
) -> AcceleratedSegmentResult:
    """``segment`` finished with ``result`` over an empty catalog."""
    observation = _observation(
        military_delta_2x=segment.military_delta_2x,
        warship_delta=segment.warship_delta,
        freighter_delta=segment.freighter_delta,
    )
    catalog = ActionCatalog((), (), {})
    return AcceleratedSegmentResult(
        segment=segment,
        observation=observation,
        result=result,
        catalog=catalog,
        problem=build_inference_problem(observation, catalog),
        policy_steps_attempted=[],
        step_diagnostics=[],
    )


def finished_row_complete(
    orchestration: InferenceStreamOrchestration, *solves: AcceleratedSegmentResult
) -> RowComplete:
    """The stream terminal of ``orchestration`` once ``solves`` are its solved segments."""
    orchestration.segment_solves.extend(solves)
    orchestration.current_segment_index = len(orchestration.segments)
    row_complete = orchestration.exhausted_segments_row_complete()
    assert row_complete is not None
    return row_complete


def window_backfill_orchestration(turn: TurnInfo, score: Score) -> InferenceStreamOrchestration:
    """A backfill row showing the accel window of ``TWO_SEGMENTS``."""
    source = AcceleratedBackfillSource(
        source_turn_number=3, source_turn=turn, source_score=score, segments=TWO_SEGMENTS
    )
    return backfill_orchestration(turn, score, source, target_host_turn=TWO_SEGMENTS[0].host_turn)


def batch_backfill_payload(
    monkeypatch: pytest.MonkeyPatch, turn: TurnInfo, solved: AcceleratedSegmentResult
) -> dict[str, object]:
    """The batch row backfilled from ``solved``, the window of ``TWO_SEGMENTS``, without solving."""
    score = turn.scores[0]
    path = window_backfill_orchestration(turn, score).path
    monkeypatch.setattr(analytic, "solve_accelerated_segments", lambda *_args, **_kwargs: (solved,))
    return analytic._run_accelerated_inference(score, turn, path).payload
