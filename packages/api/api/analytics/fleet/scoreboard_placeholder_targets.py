"""Scoreboard placeholder build counts shared by fleet materialization."""

from __future__ import annotations

from dataclasses import dataclass

from api.concepts.accelerated_scoreboard import (
    HOMEBASE_STARTING_FREIGHTER_ENGINE_ID,
    HOMEBASE_STARTING_FREIGHTER_HULL_ID,
    AppearanceTurns,
    is_first_reliable_scoreboard_turn,
)
from api.concepts.accelerated_scoreboard_split import (
    accelerated_inference_segments,
    segment_first_appearance,
)
from api.concepts.scoreboard_deltas import reported_scoreboard_deltas
from api.concepts.scoreboard_rows import has_inferable_scoreboard_row
from api.models.game import GameSettings, TurnInfo
from api.models.player import Score


@dataclass(frozen=True)
class ScoreboardPlaceholderTarget:
    """Ships one scoreboard segment reports built, keyed by the scoreboard turn that reports them.

    ``segment_scoreboard_turn`` is also the scores scope holding the segment's inference.
    ``first_appearance`` is the turns on which those ships can first appear. Both deltas
    are build counts, never negative.
    """

    segment_scoreboard_turn: int
    first_appearance: AppearanceTurns
    warship_delta: int
    freighter_delta: int


def homeworld_starting_freighter_hull_id() -> int:
    return HOMEBASE_STARTING_FREIGHTER_HULL_ID


def homeworld_starting_freighter_engine_id() -> int:
    return HOMEBASE_STARTING_FREIGHTER_ENGINE_ID


def is_first_reliable_accelerated_shell_turn(shell_turn: int, turn: TurnInfo) -> bool:
    """Return whether this shell turn is the first reliable accelerated scoreboard row."""
    return is_first_reliable_scoreboard_turn(shell_turn, turn.settings)


def scoreboard_placeholder_targets(
    score: Score,
    turn: TurnInfo,
) -> tuple[ScoreboardPlaceholderTarget, ...] | None:
    """Return placeholder build targets for accelerated segments or normal scoreboard deltas.

    None when the row reports no builds: a row that is not inferable (turn 1, an
    unreliable accelerated turn, another turn's row), a row whose deltas are not
    known (an unknown or late-joiner row), or builds no turn could hold.
    """
    if not has_inferable_scoreboard_row(score, turn):
        return None
    segments = accelerated_inference_segments(score, turn)
    if segments is not None:
        segment_builds = [
            (segment.scoreboard_turn, segment.warship_delta, segment.freighter_delta)
            for segment in segments
        ]
    else:
        reported = reported_scoreboard_deltas(score, turn)
        if reported is None:
            return None
        segment_builds = [(turn.settings.turn, reported.warship_delta, reported.freighter_delta)]
    targets = tuple(
        target
        for scoreboard_turn, warship_delta, freighter_delta in segment_builds
        if (
            target := _placeholder_target(
                scoreboard_turn,
                warship_builds=max(0, warship_delta),
                freighter_builds=max(0, freighter_delta),
                settings=turn.settings,
            )
        )
        is not None
    )
    return targets or None


def _placeholder_target(
    scoreboard_turn: int,
    *,
    warship_builds: int,
    freighter_builds: int,
    settings: GameSettings,
) -> ScoreboardPlaceholderTarget | None:
    if warship_builds == 0 and freighter_builds == 0:
        return None
    first_appearance = segment_first_appearance(scoreboard_turn, settings)
    if first_appearance is None:
        return None
    return ScoreboardPlaceholderTarget(
        segment_scoreboard_turn=scoreboard_turn,
        first_appearance=first_appearance,
        warship_delta=warship_builds,
        freighter_delta=freighter_builds,
    )
