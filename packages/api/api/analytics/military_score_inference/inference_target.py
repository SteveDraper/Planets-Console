"""Build inference observations for a scoreboard row and load its accelerated backfill source."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from api.analytics.military_score_inference.accelerated_start import (
    SCOREBOARD_MILITARY_PARTITION_SLACK_2X,
    needs_accelerated_backfill,
    scoreboard_host_turn,
)
from api.analytics.military_score_inference.models import InferenceObservation
from api.concepts.accelerated_scoreboard import first_reliable_accelerated_scoreboard_turn
from api.concepts.accelerated_scoreboard_split import (
    AcceleratedInferenceSegment,
    accelerated_inference_segments,
    first_reliable_row_deltas,
)
from api.concepts.scoreboard_deltas import ReportedScoreboardDeltas, ScoreboardDeltaSource
from api.concepts.scoreboard_rows import has_inferable_scoreboard_row
from api.concepts.ship_limit import is_at_or_over_shared_ship_limit, reported_ships_for_score
from api.models.game import TurnInfo
from api.models.player import Score

ScoreboardTurnLoader = Callable[[int], TurnInfo | None]


@dataclass(frozen=True)
class AcceleratedBackfillSource:
    """First reliable scoreboard turn and accelerated segments for backfill."""

    source_turn: TurnInfo
    source_score: Score
    segments: tuple[AcceleratedInferenceSegment, ...]
    source_turn_number: int


def is_after_ship_limit(turn: TurnInfo, score: Score) -> bool:
    """Return whether ship-limit queue rules apply for this player on this turn."""
    settings = turn.settings
    if settings.shiplimittype != 0:
        player_ships = reported_ships_for_score(score)
        player_limit = (
            settings.plsminships
            + settings.plsextraships
            + settings.plsshipsperplanet * score.planets
        )
        return player_ships >= player_limit
    return is_at_or_over_shared_ship_limit(turn)


def prior_scoreboard_row_score(
    score: Score,
    turn: TurnInfo,
    load_scoreboard_turn: ScoreboardTurnLoader | None,
) -> Score | None:
    if load_scoreboard_turn is None:
        return None
    prior_turn_number = turn.settings.turn - 1
    if prior_turn_number < 1:
        return None
    prior_turn = load_scoreboard_turn(prior_turn_number)
    if prior_turn is None:
        return None
    return next((row for row in prior_turn.scores if row.ownerid == score.ownerid), None)


def observation_from_deltas(
    score: Score,
    turn: TurnInfo,
    deltas: ReportedScoreboardDeltas,
    *,
    military_partition_slack_2x: int = SCOREBOARD_MILITARY_PARTITION_SLACK_2X,
) -> InferenceObservation:
    return InferenceObservation(
        player_id=score.ownerid,
        turn=turn.settings.turn,
        military_delta_2x=deltas.military_delta_2x,
        warship_delta=deltas.warship_delta,
        freighter_delta=deltas.freighter_delta,
        priority_point_delta=deltas.priority_point_delta,
        starbases_owned=score.starbases,
        is_after_ship_limit=is_after_ship_limit(turn, score),
        military_partition_slack_2x=military_partition_slack_2x,
        scoreboard_delta_source=deltas.delta_source,
        planet_delta=deltas.planet_delta,
        starbase_delta=deltas.starbase_delta,
    )


def observation_from_accelerated_segment(
    score: Score,
    turn: TurnInfo,
    segment: AcceleratedInferenceSegment,
) -> InferenceObservation:
    return observation_from_deltas(
        score,
        turn,
        replace(
            first_reliable_row_deltas(score, turn),
            military_delta_2x=segment.military_delta_2x,
            warship_delta=segment.warship_delta,
            freighter_delta=segment.freighter_delta,
            priority_point_delta=segment.priority_point_delta,
            delta_source=ScoreboardDeltaSource.ACCELERATED_SEGMENT,
        ),
    )


def load_accelerated_backfill_source_for_host_turn(
    score: Score,
    turn: TurnInfo,
    *,
    host_turn: int,
    load_scoreboard_turn: ScoreboardTurnLoader,
) -> AcceleratedBackfillSource | None:
    """Load accelerated segments from the first reliable scoreboard turn for backfill."""
    if not needs_accelerated_backfill(turn.settings.turn, turn.settings):
        return None

    scoreboard_turn_host = scoreboard_host_turn(turn.settings.turn)
    if scoreboard_turn_host is None or scoreboard_turn_host != host_turn:
        return None

    source_turn_number = first_reliable_accelerated_scoreboard_turn(turn.settings)
    if source_turn_number is None:
        return None

    source_turn = load_scoreboard_turn(source_turn_number)
    if source_turn is None:
        return None

    source_score = next(
        (row for row in source_turn.scores if row.ownerid == score.ownerid),
        None,
    )
    if source_score is None or not has_inferable_scoreboard_row(source_score, source_turn):
        return None

    segments = accelerated_inference_segments(source_score, source_turn)
    if segments is None:
        return None

    return AcceleratedBackfillSource(
        source_turn=source_turn,
        source_score=source_score,
        segments=segments,
        source_turn_number=source_turn_number,
    )
