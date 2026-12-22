"""Resolve which inference orchestration path applies for a scoreboard row."""

from __future__ import annotations

from dataclasses import dataclass, replace

from api.analytics.military_score_inference.accelerated_start import (
    scoreboard_host_turn,
)
from api.analytics.military_score_inference.inference_target import (
    AcceleratedBackfillSource,
    ScoreboardTurnLoader,
    build_inference_observation,
    load_accelerated_backfill_source_for_host_turn,
    observation_from_accelerated_segment,
)
from api.analytics.military_score_inference.models import InferenceObservation
from api.concepts.accelerated_scoreboard_split import (
    REPORTED_HOST_TURN_SEGMENT_ID,
    AcceleratedInferenceSegment,
    accelerated_inference_segments,
)
from api.concepts.scoreboard_deltas import ReportedScoreboardDeltas, reported_scoreboard_deltas
from api.concepts.scoreboard_rows import has_inferable_scoreboard_row
from api.models.game import TurnInfo
from api.models.player import Score


@dataclass(frozen=True)
class NoPriorTurnPath:
    """The row has no prior host turn to infer; it is skipped as ``no_prior_turn``."""


@dataclass(frozen=True)
class AcceleratedBackfillPath:
    """An unreliable accelerated row inferred from the first reliable board's split.

    ``target_segment`` is the source's segment for the row's own host turn.
    """

    source: AcceleratedBackfillSource
    target_segment: AcceleratedInferenceSegment

    @property
    def segments(self) -> tuple[AcceleratedInferenceSegment, ...]:
        return self.source.segments

    @property
    def row_segment(self) -> AcceleratedInferenceSegment:
        """The segment the row shows: the one for its own host turn."""
        return self.target_segment

    def solve_row(self, _score: Score, _turn: TurnInfo) -> tuple[Score, TurnInfo]:
        """The scoreboard row and turn the segments solve on."""
        return self.source.source_score, self.source.source_turn

    def row_observation(self, score: Score, turn: TurnInfo) -> InferenceObservation:
        """The target segment's observation, on the row's own turn."""
        segment_observation = observation_from_accelerated_segment(
            self.source.source_score,
            self.source.source_turn,
            self.target_segment,
        )
        return replace(segment_observation, turn=turn.settings.turn)


@dataclass(frozen=True)
class AcceleratedSplitPath:
    """A host-processed accelerated row whose reported deltas split into segments."""

    deltas: ReportedScoreboardDeltas
    segments: tuple[AcceleratedInferenceSegment, ...]

    @property
    def row_segment(self) -> AcceleratedInferenceSegment:
        """The segment the row shows: the reported host turn, which every split has."""
        return next(
            segment
            for segment in self.segments
            if segment.segment_id == REPORTED_HOST_TURN_SEGMENT_ID
        )

    def solve_row(self, score: Score, turn: TurnInfo) -> tuple[Score, TurnInfo]:
        """The scoreboard row and turn the segments solve on."""
        return score, turn

    def row_observation(self, score: Score, turn: TurnInfo) -> InferenceObservation:
        return build_inference_observation(score, turn, self.deltas)


@dataclass(frozen=True)
class PolicyLadderPath:
    """A row inferred from its own reported deltas with the policy ladder."""

    deltas: ReportedScoreboardDeltas

    def row_observation(self, score: Score, turn: TurnInfo) -> InferenceObservation:
        return build_inference_observation(score, turn, self.deltas)


AcceleratedPath = AcceleratedBackfillPath | AcceleratedSplitPath
InferableRowPath = AcceleratedPath | PolicyLadderPath
InferencePathResolution = InferableRowPath | NoPriorTurnPath


def _accelerated_backfill_path(
    score: Score,
    turn: TurnInfo,
    *,
    load_scoreboard_turn: ScoreboardTurnLoader | None,
) -> AcceleratedBackfillPath | None:
    if load_scoreboard_turn is None:
        return None
    target_host_turn = scoreboard_host_turn(turn.settings.turn)
    if target_host_turn is None:
        return None
    source = load_accelerated_backfill_source_for_host_turn(
        score,
        turn,
        host_turn=target_host_turn,
        load_scoreboard_turn=load_scoreboard_turn,
    )
    if source is None:
        return None
    target_segment = next(
        (segment for segment in source.segments if segment.host_turn == target_host_turn),
        None,
    )
    if target_segment is None:
        return None
    return AcceleratedBackfillPath(source=source, target_segment=target_segment)


def resolve_inference_path(
    score: Score,
    turn: TurnInfo,
    *,
    load_scoreboard_turn: ScoreboardTurnLoader | None = None,
) -> InferencePathResolution:
    """Pick the inference orchestration path, with what that path infers from.

    A row whose deltas are not known (an unknown or late-joiner row) has no prior
    host turn to infer, whatever else holds, so that is decided first. A backfill
    row carries the loaded source, so no consumer loads it again.
    """
    deltas = reported_scoreboard_deltas(score, turn)
    if deltas is None:
        return NoPriorTurnPath()

    if not has_inferable_scoreboard_row(score, turn):
        backfill = _accelerated_backfill_path(
            score,
            turn,
            load_scoreboard_turn=load_scoreboard_turn,
        )
        return backfill if backfill is not None else NoPriorTurnPath()

    segments = accelerated_inference_segments(score, turn)
    if segments is not None:
        return AcceleratedSplitPath(deltas, segments)

    return PolicyLadderPath(deltas)
