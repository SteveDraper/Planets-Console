"""Resolve the catalog context a corpus case checks coverage against, as inference would."""

from __future__ import annotations

from dataclasses import dataclass
from typing import assert_never

from api.analytics.military_score_inference.accelerated_start import scoreboard_host_turn
from api.analytics.military_score_inference.inference_path import (
    InferencePath,
    NoPriorTurnPath,
    resolve_inference_path,
)
from api.analytics.military_score_inference.inference_target import (
    ScoreboardTurnLoader,
    build_inference_observation,
    load_accelerated_backfill_source_for_host_turn,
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
    if isinstance(resolution, NoPriorTurnPath):
        return None
    match resolution.path:
        case InferencePath.NO_PRIOR_TURN:
            raise AssertionError("a row with no prior turn resolves to NoPriorTurnPath")
        case InferencePath.ACCELERATED_BACKFILL:
            assert load_scoreboard_turn is not None, "backfill is only resolved with a loader"
            source = load_accelerated_backfill_source_for_host_turn(
                score,
                turn,
                host_turn=host_turn,
                load_scoreboard_turn=load_scoreboard_turn,
            )
            if source is None:
                return None
            return _segment_target(
                source.source_score, source.source_turn, source.segments, host_turn
            )
        case InferencePath.ACCELERATED_SPLIT:
            assert resolution.segments is not None, "the split path always carries its segments"
            return _segment_target(score, turn, resolution.segments, host_turn)
        case InferencePath.CORPUS_PREBUILT:
            raise AssertionError("the corpus path needs a prebuilt catalog, which is not passed")
        case InferencePath.POLICY_LADDER:
            if scoreboard_host_turn(turn.settings.turn) != host_turn:
                return None
            return ResolvedInferenceTarget(
                observation=build_inference_observation(score, turn, resolution.deltas),
                turn_info=turn,
                score=score,
            )
        case _:
            assert_never(resolution.path)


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
