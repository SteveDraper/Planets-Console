"""Scoreboard change columns: the one reader and decode-time normalization.

A Planets.nu scoreboard row carries six change columns beside its totals:
``shipchange``, ``freighterchange``, ``planetchange``, ``starbasechange``,
``militarychange`` and ``prioritypointchange``. On a populated board they equal the
totals difference against the same owner's row on the prior turn. Some boards
**omit change columns**: every current-turn row has all six at 0 even where the
totals moved. Detection is per board, because idle players show all-zero rows on
populated boards.

``normalize_scoreboard`` rewrites an omitting board's rows from the prior turn's
totals and marks each row with a ``ScoreChangeSource``:

- the owner has a row on the prior board: the six columns become the totals
  difference (``PRIOR_ROW_TOTAL_DIFF``);
- the owner is absent from a prior board that has other rows, and its warship,
  freighter, planet, starbase and military totals equal its homeworld starting
  baseline: a **late joiner** (``JOINED``), columns as sent;
- otherwise (no prior turn stored, an absent owner off baseline, or an owner
  missing from the roster): ``UNKNOWN``, columns as sent.

``scoreboard_row_changes`` is the only reader of the six columns for every
consumer. It returns ``None`` for ``UNKNOWN`` and ``JOINED`` rows, so an unknown row
is never read as zero. ``reported_scoreboard_deltas`` is built on it: the build
deltas a row reports for its host turn, in the units inference reads (2x military),
or ``None`` when the row has no known prior host turn to infer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum

from api.concepts.accelerated_scoreboard import (
    ScoreboardSnapshot,
    is_non_accelerated_opening_reveal,
    opening_reveal_baseline,
    prior_chain_turn,
)
from api.concepts.scoreboard_rows import (
    has_inferable_scoreboard_row,
    is_current_turn_score,
    iter_current_turn_scores,
)
from api.exceptions import CoreAPIError
from api.models.game import TurnInfo
from api.models.player import Score, ScoreChangeSource

_COLUMNS_NOT_KNOWN = frozenset({ScoreChangeSource.UNKNOWN, ScoreChangeSource.JOINED})


@dataclass(frozen=True)
class ScoreboardRowChanges:
    """The six scoreboard change columns of one row, as stored (1x units)."""

    ships: int
    freighters: int
    planets: int
    starbases: int
    military: int
    priority_points: int


_NO_CHANGES = ScoreboardRowChanges(
    ships=0, freighters=0, planets=0, starbases=0, military=0, priority_points=0
)


def _stored_columns(score: Score) -> ScoreboardRowChanges:
    return ScoreboardRowChanges(
        ships=score.shipchange,
        freighters=score.freighterchange,
        planets=score.planetchange,
        starbases=score.starbasechange,
        military=score.militarychange,
        priority_points=score.prioritypointchange,
    )


def scoreboard_row_changes(score: Score) -> ScoreboardRowChanges | None:
    """The row's six change columns, or None when they are not known.

    None for ``UNKNOWN`` rows (no usable prior row) and ``JOINED`` rows (no prior
    host turn). Reported and derived rows return their columns as stored.
    """
    if score.change_source in _COLUMNS_NOT_KNOWN:
        return None
    return _stored_columns(score)


class ScoreboardDeltaSource(StrEnum):
    """Where an inference observation's build deltas came from."""

    OPENING_BASELINE = "opening_baseline"
    REPORTED_CHANGE_FIELDS = "reported_change_fields"
    PRIOR_ROW_TOTAL_DIFF = "prior_row_total_diff"
    ACCELERATED_SEGMENT = "accelerated_segment"


_DELTA_SOURCE_BY_CHANGE_SOURCE = {
    ScoreChangeSource.REPORTED: ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF: ScoreboardDeltaSource.PRIOR_ROW_TOTAL_DIFF,
}


@dataclass(frozen=True)
class ReportedScoreboardDeltas:
    """Per-row build deltas a score row reports for its host turn."""

    military_delta_2x: int
    warship_delta: int
    freighter_delta: int
    priority_point_delta: int
    planet_delta: int
    starbase_delta: int
    delta_source: ScoreboardDeltaSource


def reported_scoreboard_deltas(score: Score, turn: TurnInfo) -> ReportedScoreboardDeltas | None:
    """Build deltas this score row reports for its host turn, or None when not known.

    On the non-accelerated opening reveal: the totals minus the owner's homeworld
    baseline. Otherwise the row's change columns, with military in 2x units. None
    for ``UNKNOWN`` and ``JOINED`` rows: neither has a prior host turn to infer. None
    on the opening reveal for an owner missing from the roster: its baseline is not
    known.
    """
    if is_non_accelerated_opening_reveal(turn.settings.turn, turn.settings):
        baseline = opening_reveal_baseline(score, turn)
        if baseline is None:
            return None
        return ReportedScoreboardDeltas(
            military_delta_2x=2 * (score.militaryscore - baseline.militaryscore),
            warship_delta=score.capitalships - baseline.capitalships,
            freighter_delta=score.freighters - baseline.freighters,
            priority_point_delta=score.prioritypoints - baseline.prioritypoints,
            planet_delta=score.planets - baseline.planets,
            starbase_delta=score.starbases - baseline.starbases,
            delta_source=ScoreboardDeltaSource.OPENING_BASELINE,
        )
    changes = scoreboard_row_changes(score)
    if changes is None:
        return None
    return ReportedScoreboardDeltas(
        military_delta_2x=2 * changes.military,
        warship_delta=changes.ships,
        freighter_delta=changes.freighters,
        priority_point_delta=changes.priority_points,
        planet_delta=changes.planets,
        starbase_delta=changes.starbases,
        delta_source=_DELTA_SOURCE_BY_CHANGE_SOURCE[score.change_source],
    )


def board_omits_change_columns(turn: TurnInfo) -> bool:
    """True when the board has a current-turn row and all of them have six zero columns.

    Read it on a raw board: a normalized board carries derived columns.
    """
    has_current_row = False
    for score in iter_current_turn_scores(turn):
        has_current_row = True
        if _stored_columns(score) != _NO_CHANGES:
            return False
    return has_current_row


def board_normalizes(turn: TurnInfo) -> bool:
    """True when an omitting board on this turn is normalized against its prior turn.

    Excludes turn 1, the unreliable accelerated turns 2..N-1, the first reliable
    turn N (its chain starts there), the non-accelerated turn-2 opening reveal and
    pre-host boards (no current-turn rows). Boards do not mix turns, so any one row
    decides.
    """
    settings = turn.settings
    return (
        any(has_inferable_scoreboard_row(score, turn) for score in turn.scores)
        and not is_non_accelerated_opening_reveal(settings.turn, settings)
        and prior_chain_turn(settings, settings.turn) is not None
    )


def board_depends_on_prior(turn: TurnInfo) -> bool:
    """True when this raw board is normalized against its prior turn.

    The board is on a turn that normalizes and omits its change columns. Read it on
    a raw board: a normalized board carries derived columns.
    """
    return board_normalizes(turn) and board_omits_change_columns(turn)


def normalize_scoreboard(
    turn: TurnInfo,
    load_prior_turn: Callable[[], TurnInfo | None],
) -> TurnInfo:
    """Return ``turn`` with an omitting board's change columns derived from the prior turn.

    ``load_prior_turn`` returns the raw stored turn ``prior_chain_turn(settings, T)``,
    or None when it is not stored; it is called only when ``board_depends_on_prior``.
    Otherwise ``turn`` is returned as is. The input is never mutated: rewritten rows
    are new ``Score`` objects in a new ``TurnInfo``.
    """
    if not board_depends_on_prior(turn):
        return turn
    prior_turn = load_prior_turn()
    prior_rows = {} if prior_turn is None else _prior_rows_by_owner(turn, prior_turn)
    return replace(
        turn,
        scores=[
            _normalized_row(score, prior_rows, turn)
            if is_current_turn_score(score, turn)
            else score
            for score in turn.scores
        ],
    )


def _prior_rows_by_owner(turn: TurnInfo, prior_turn: TurnInfo) -> dict[int, Score]:
    expected_prior = prior_chain_turn(turn.settings, turn.settings.turn)
    if prior_turn.settings.turn != expected_prior:
        raise CoreAPIError(
            f"Scoreboard normalization of turn {turn.settings.turn} was given turn "
            f"{prior_turn.settings.turn} as its prior; expected turn {expected_prior}"
        )
    return {score.ownerid: score for score in iter_current_turn_scores(prior_turn)}


def _normalized_row(
    score: Score,
    prior_rows: dict[int, Score],
    turn: TurnInfo,
) -> Score:
    prior_row = prior_rows.get(score.ownerid)
    if prior_row is not None:
        return replace(
            score,
            shipchange=score.capitalships - prior_row.capitalships,
            freighterchange=score.freighters - prior_row.freighters,
            planetchange=score.planets - prior_row.planets,
            starbasechange=score.starbases - prior_row.starbases,
            militarychange=score.militaryscore - prior_row.militaryscore,
            prioritypointchange=score.prioritypoints - prior_row.prioritypoints,
            change_source=ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF,
        )
    baseline = opening_reveal_baseline(score, turn)
    if prior_rows and baseline is not None and _totals_at_baseline(score, baseline):
        return replace(score, change_source=ScoreChangeSource.JOINED)
    return replace(score, change_source=ScoreChangeSource.UNKNOWN)


def _totals_at_baseline(score: Score, baseline: ScoreboardSnapshot) -> bool:
    """Warship, freighter, planet, starbase and military totals equal the starting baseline.

    Priority points are excluded: an open-slot joiner can show points on its first row.
    """
    return (
        score.capitalships == baseline.capitalships
        and score.freighters == baseline.freighters
        and score.planets == baseline.planets
        and score.starbases == baseline.starbases
        and score.militaryscore == baseline.militaryscore
    )
