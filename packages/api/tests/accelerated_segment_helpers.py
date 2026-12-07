"""Accelerated segment orchestrations for tests that drive segment ladders.

The split solves an accel window segment, then the reported host turn segment.
"""

from __future__ import annotations

from api.analytics.military_score_inference.inference_path import (
    AcceleratedBackfillPath,
    AcceleratedSplitPath,
)
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
)
from api.analytics.military_score_inference.inference_target import AcceleratedBackfillSource
from api.concepts.accelerated_scoreboard_split import (
    ACCEL_WINDOW_SEGMENT_ID,
    REPORTED_HOST_TURN_SEGMENT_ID,
    AcceleratedInferenceSegment,
)
from api.concepts.scoreboard_deltas import ReportedScoreboardDeltas, ScoreboardDeltaSource
from api.models.game import TurnInfo
from api.models.player import Score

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
