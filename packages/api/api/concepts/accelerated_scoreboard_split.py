"""The first reliable accelerated scoreboard row, split into inference segments.

On turn N (``settings.acceleratedturns``) a row shows current totals and the change
columns of host turn N-1 only. It splits into two segments:

1. **Reported host turn** (N-1): the row's reported deltas.
2. **Accelerated window** (host turns before N-1): the military residual
   ``(militaryscore - baseline) - militarychange``, plus ship builds from the
   totals at host turn N-1 (current totals minus the 1x change columns) against
   the turn-1 baseline.

Turn N is never normalized, so its change columns are always known. A row on
turn N whose columns read as unknown is an invariant violation and raises
``FirstReliableRowChangesUnknownError``.
"""

from __future__ import annotations

from dataclasses import dataclass

from api.concepts.accelerated_scoreboard import (
    FIRST_BUILD_APPEARANCE_TURN,
    AppearanceTurns,
    ScoreboardSnapshot,
    cumulative_military_delta_2x,
    is_accelerated_backfill_scoreboard_turn,
    is_first_reliable_scoreboard_turn,
    starting_scoreboard_snapshot,
)
from api.concepts.scoreboard_deltas import (
    ReportedScoreboardDeltas,
    ScoreboardRowChanges,
    reported_scoreboard_deltas,
    scoreboard_row_changes,
)
from api.exceptions import CoreAPIError
from api.models.game import GameSettings, TurnInfo
from api.models.player import Score

ACCEL_WINDOW_SEGMENT_ID = "accel_window"
REPORTED_HOST_TURN_SEGMENT_ID = "reported_host_turn"


class FirstReliableRowChangesUnknownError(CoreAPIError):
    """A first reliable accelerated row has no known change columns."""


@dataclass(frozen=True)
class AcceleratedInferenceSegment:
    """One accelerated-start inference target (accel window or reported host turn)."""

    segment_id: str
    host_turn: int
    military_delta_2x: int
    warship_delta: int
    freighter_delta: int
    priority_point_delta: int

    @property
    def scoreboard_turn(self) -> int:
        """The scoreboard turn that reports this segment's builds (host turn H shows on H+1)."""
        return self.host_turn + 1

    @property
    def is_streaming_target(self) -> bool:
        """Whether live solution events apply to this segment (badge N = reported host turn)."""
        return self.segment_id == REPORTED_HOST_TURN_SEGMENT_ID


@dataclass(frozen=True)
class AcceleratedWindowShipBuilds:
    """Ship build counts inferred from the first reliable accelerated score row."""

    inferred_prior_to_reported_host_turn: ScoreboardSnapshot
    turn_one_baseline: ScoreboardSnapshot
    freighters_built_before_reported_host_turn: int
    warships_built_before_reported_host_turn: int
    freighters_built_on_reported_host_turn: int
    warships_built_on_reported_host_turn: int


def _known_on_first_reliable_row[Known](known: Known | None, score: Score, turn: TurnInfo) -> Known:
    if known is None:
        raise FirstReliableRowChangesUnknownError(
            f"Player {score.ownerid}'s row on turn {turn.settings.turn} has no known "
            f"scoreboard changes (change source {score.change_source}); the first reliable "
            "accelerated row is never normalized"
        )
    return known


def first_reliable_row_changes(score: Score, turn: TurnInfo) -> ScoreboardRowChanges:
    """The row's change columns as stored (1x); raises when they are not known."""
    return _known_on_first_reliable_row(scoreboard_row_changes(score), score, turn)


def first_reliable_row_deltas(score: Score, turn: TurnInfo) -> ReportedScoreboardDeltas:
    """The row's reported host-turn deltas (2x military); raises when they are not known."""
    return _known_on_first_reliable_row(reported_scoreboard_deltas(score, turn), score, turn)


def synthetic_scoreboard_before_reported_deltas(
    score: Score,
    changes: ScoreboardRowChanges,
) -> ScoreboardSnapshot:
    """Scoreboard totals at host turn N-1: turn N totals minus its 1x change columns."""
    return ScoreboardSnapshot(
        militaryscore=score.militaryscore - changes.military,
        capitalships=score.capitalships - changes.ships,
        freighters=score.freighters - changes.freighters,
        starbases=score.starbases - changes.starbases,
        planets=score.planets - changes.planets,
        prioritypoints=score.prioritypoints - changes.priority_points,
    )


def accelerated_window_military_delta_2x(
    score: Score,
    settings: GameSettings,
    reported: ReportedScoreboardDeltas,
) -> int:
    """Military score increase in the accelerated window before the reported host turn (2x)."""
    return cumulative_military_delta_2x(score, settings) - reported.military_delta_2x


def infer_accelerated_window_ship_builds(
    score: Score,
    turn: TurnInfo,
) -> AcceleratedWindowShipBuilds | None:
    """Split ship builds across the accelerated window vs the reported host turn.

    Only defined on the first reliable scoreboard turn (``turn == acceleratedturns``).
    """
    if not is_first_reliable_scoreboard_turn(turn.settings.turn, turn.settings):
        return None
    return _window_ship_builds(score, turn.settings, first_reliable_row_changes(score, turn))


def _window_ship_builds(
    score: Score,
    settings: GameSettings,
    changes: ScoreboardRowChanges,
) -> AcceleratedWindowShipBuilds:
    baseline = starting_scoreboard_snapshot(settings)
    prior_to_reported_host_turn = synthetic_scoreboard_before_reported_deltas(score, changes)
    return AcceleratedWindowShipBuilds(
        inferred_prior_to_reported_host_turn=prior_to_reported_host_turn,
        turn_one_baseline=baseline,
        freighters_built_before_reported_host_turn=max(
            0, prior_to_reported_host_turn.freighters - baseline.freighters
        ),
        warships_built_before_reported_host_turn=max(
            0, prior_to_reported_host_turn.capitalships - baseline.capitalships
        ),
        freighters_built_on_reported_host_turn=max(0, changes.freighters),
        warships_built_on_reported_host_turn=max(0, changes.ships),
    )


def accelerated_inference_segments(
    score: Score,
    turn: TurnInfo,
) -> tuple[AcceleratedInferenceSegment, ...] | None:
    """Split the first reliable accelerated row into accel-window and reported-host-turn targets.

    None on any other turn.
    """
    settings = turn.settings
    if not is_first_reliable_scoreboard_turn(settings.turn, settings):
        return None

    builds = _window_ship_builds(score, settings, first_reliable_row_changes(score, turn))
    reported = first_reliable_row_deltas(score, turn)
    segments: list[AcceleratedInferenceSegment] = []

    accel_segment = AcceleratedInferenceSegment(
        segment_id=ACCEL_WINDOW_SEGMENT_ID,
        host_turn=settings.turn - 2,
        military_delta_2x=accelerated_window_military_delta_2x(score, settings, reported),
        warship_delta=builds.warships_built_before_reported_host_turn,
        freighter_delta=builds.freighters_built_before_reported_host_turn,
        priority_point_delta=0,
    )
    if _segment_has_inference_targets(accel_segment):
        segments.append(accel_segment)

    segments.append(
        AcceleratedInferenceSegment(
            segment_id=REPORTED_HOST_TURN_SEGMENT_ID,
            host_turn=settings.turn - 1,
            military_delta_2x=reported.military_delta_2x,
            warship_delta=reported.warship_delta,
            freighter_delta=reported.freighter_delta,
            priority_point_delta=reported.priority_point_delta,
        )
    )
    return tuple(segments)


def segment_first_appearance(
    scoreboard_turn: int, settings: GameSettings
) -> AppearanceTurns | None:
    """Turns on which builds reported for ``scoreboard_turn`` can first appear.

    The accelerated window's builds (scoreboard turn N-1) can first appear on any
    backfill turn up to it; every other segment's builds appear on its scoreboard
    turn. None when no turn could hold the builds (scoreboard turn 1, which is the
    empty window when N=2).
    """
    if scoreboard_turn < FIRST_BUILD_APPEARANCE_TURN:
        return None
    if is_accelerated_backfill_scoreboard_turn(scoreboard_turn, settings):
        return AppearanceTurns(first=FIRST_BUILD_APPEARANCE_TURN, last=scoreboard_turn)
    return AppearanceTurns.single(scoreboard_turn)


def _segment_has_inference_targets(segment: AcceleratedInferenceSegment) -> bool:
    return (
        segment.military_delta_2x != 0
        or segment.warship_delta != 0
        or segment.freighter_delta != 0
        or segment.priority_point_delta != 0
    )
