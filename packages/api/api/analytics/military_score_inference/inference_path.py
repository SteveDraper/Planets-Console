"""Resolve which inference orchestration path applies for a scoreboard row."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from api.analytics.military_score_inference.accelerated_start import (
    scoreboard_host_turn,
)
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.inference_target import (
    ScoreboardTurnLoader,
    load_accelerated_backfill_source_for_host_turn,
)
from api.concepts.accelerated_scoreboard_split import (
    AcceleratedInferenceSegment,
    accelerated_inference_segments,
)
from api.concepts.scoreboard_deltas import ReportedScoreboardDeltas, reported_scoreboard_deltas
from api.concepts.scoreboard_rows import has_inferable_scoreboard_row
from api.models.game import TurnInfo
from api.models.player import Score


class InferencePath(Enum):
    """High-level inference orchestration path for one scoreboard row."""

    CORPUS_PREBUILT = "corpus_prebuilt"
    ACCELERATED_BACKFILL = "accelerated_backfill"
    ACCELERATED_SPLIT = "accelerated_split"
    POLICY_LADDER = "policy_ladder"
    NO_PRIOR_TURN = "no_prior_turn"


@dataclass(frozen=True)
class NoPriorTurnPath:
    """The row has no prior host turn to infer; it is skipped as ``no_prior_turn``."""

    @property
    def path(self) -> InferencePath:
        return InferencePath.NO_PRIOR_TURN


@dataclass(frozen=True)
class InferableRowPath:
    """A row whose host-turn deltas are known, and the path that infers it.

    ``segments`` is set only on the accelerated split path.
    """

    path: InferencePath
    deltas: ReportedScoreboardDeltas
    segments: tuple[AcceleratedInferenceSegment, ...] | None = None


InferencePathResolution = InferableRowPath | NoPriorTurnPath


def _can_attempt_accelerated_backfill(
    score: Score,
    turn: TurnInfo,
    *,
    load_scoreboard_turn: ScoreboardTurnLoader | None,
) -> bool:
    if load_scoreboard_turn is None:
        return False
    target_host_turn = scoreboard_host_turn(turn.settings.turn)
    if target_host_turn is None:
        return False
    return (
        load_accelerated_backfill_source_for_host_turn(
            score,
            turn,
            host_turn=target_host_turn,
            load_scoreboard_turn=load_scoreboard_turn,
        )
        is not None
    )


def resolve_inference_path(
    score: Score,
    turn: TurnInfo,
    *,
    catalog: ActionCatalog | None = None,
    load_scoreboard_turn: ScoreboardTurnLoader | None = None,
) -> InferencePathResolution:
    """Pick the inference orchestration path, with the row's known deltas.

    A row whose deltas are not known (an unknown or late-joiner row) has no prior
    host turn to infer, whatever else holds, so that is decided first.
    """
    deltas = reported_scoreboard_deltas(score, turn)
    if deltas is None:
        return NoPriorTurnPath()

    if not has_inferable_scoreboard_row(score, turn):
        if _can_attempt_accelerated_backfill(
            score,
            turn,
            load_scoreboard_turn=load_scoreboard_turn,
        ):
            return InferableRowPath(InferencePath.ACCELERATED_BACKFILL, deltas)
        return NoPriorTurnPath()

    if catalog is not None:
        return InferableRowPath(InferencePath.CORPUS_PREBUILT, deltas)

    segments = accelerated_inference_segments(score, turn)
    if segments is not None:
        return InferableRowPath(InferencePath.ACCELERATED_SPLIT, deltas, segments)

    return InferableRowPath(InferencePath.POLICY_LADDER, deltas)
