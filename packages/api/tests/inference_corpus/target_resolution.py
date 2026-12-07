"""Resolve the catalog context a corpus case checks coverage against, as inference would."""

from __future__ import annotations

from dataclasses import dataclass
from typing import assert_never

from api.analytics.military_score_inference.accelerated_start import scoreboard_host_turn
from api.analytics.military_score_inference.inference_path import (
    AcceleratedBackfillPath,
    AcceleratedSplitPath,
    NoPriorTurnPath,
    PolicyLadderPath,
    resolve_inference_path,
)
from api.analytics.military_score_inference.inference_target import (
    ScoreboardTurnLoader,
    observation_from_accelerated_segment,
)
from api.analytics.military_score_inference.models import InferenceObservation
from api.concepts.accelerated_scoreboard_split import AcceleratedInferenceSegment
from api.models.game import TurnInfo
from api.models.player import Score


@dataclass(frozen=True)
class ResolvedInferenceTarget:
    """Observation and turn snapshot used to build the action catalog for one host turn."""

    observation: InferenceObservation
    turn_info: TurnInfo
    score: Score


def resolve_inference_target_for_host_turn(
    score: Score,
    turn: TurnInfo,
    *,
    host_turn: int,
    load_scoreboard_turn: ScoreboardTurnLoader | None = None,
) -> ResolvedInferenceTarget | None:
    """Resolve catalog context for ``host_turn`` along the row's inference path.

    Returns None when inference has no target for that host turn: the row has nothing to
    infer, its accelerated segments do not cover ``host_turn``, or its scoreboard reports
    another host turn.
    """
    resolution = resolve_inference_path(score, turn, load_scoreboard_turn=load_scoreboard_turn)
    match resolution:
        case NoPriorTurnPath():
            return None
        case AcceleratedBackfillPath(source=source, target_segment=target_segment):
            return _segment_target(
                source.source_score, source.source_turn, (target_segment,), host_turn
            )
        case AcceleratedSplitPath(segments=segments):
            return _segment_target(score, turn, segments, host_turn)
        case PolicyLadderPath():
            if scoreboard_host_turn(turn.settings.turn) != host_turn:
                return None
            return ResolvedInferenceTarget(
                observation=resolution.row_observation(score, turn),
                turn_info=turn,
                score=score,
            )
        case _:
            assert_never(resolution)


def _segment_target(
    score: Score,
    turn: TurnInfo,
    segments: tuple[AcceleratedInferenceSegment, ...],
    host_turn: int,
) -> ResolvedInferenceTarget | None:
    segment = next((segment for segment in segments if segment.host_turn == host_turn), None)
    if segment is None:
        return None
    return ResolvedInferenceTarget(
        observation=observation_from_accelerated_segment(score, turn, segment),
        turn_info=turn,
        score=score,
    )
