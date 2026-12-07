"""Scoreboard placeholder build counts shared by fleet materialization."""

from __future__ import annotations

from dataclasses import dataclass

from api.concepts.accelerated_scoreboard import (
    HOMEBASE_STARTING_FREIGHTER_ENGINE_ID,
    HOMEBASE_STARTING_FREIGHTER_HULL_ID,
    is_first_reliable_scoreboard_turn,
)
from api.concepts.accelerated_scoreboard_split import accelerated_inference_segments
from api.concepts.scoreboard_deltas import reported_scoreboard_deltas
from api.models.game import TurnInfo
from api.models.player import Score


@dataclass(frozen=True)
class ScoreboardPlaceholderTarget:
    """One inferred placeholder group keyed by host turn."""

    host_turn: int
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

    None when the row reports no builds, including a row whose deltas are not known
    (an unknown or late-joiner row).
    """
    segments = accelerated_inference_segments(score, turn)
    if segments is not None:
        return tuple(
            ScoreboardPlaceholderTarget(
                host_turn=segment.host_turn,
                warship_delta=segment.warship_delta,
                freighter_delta=segment.freighter_delta,
            )
            for segment in segments
        )

    reported = reported_scoreboard_deltas(score, turn)
    if reported is None:
        return None
    turn_number = turn.settings.turn
    targets: list[ScoreboardPlaceholderTarget] = []
    warship_builds = max(0, reported.warship_delta)
    freighter_builds = max(0, reported.freighter_delta)
    if warship_builds > 0:
        targets.append(
            ScoreboardPlaceholderTarget(
                host_turn=turn_number,
                warship_delta=warship_builds,
                freighter_delta=0,
            )
        )
    if freighter_builds > 0:
        targets.append(
            ScoreboardPlaceholderTarget(
                host_turn=turn_number,
                warship_delta=0,
                freighter_delta=freighter_builds,
            )
        )
    return tuple(targets) if targets else None
