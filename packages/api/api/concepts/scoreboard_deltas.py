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
is never read as zero.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from api.concepts.accelerated_scoreboard import (
    homeworld_starting_baseline,
    is_non_accelerated_opening_reveal,
    prior_chain_turn,
)
from api.concepts.scoreboard_rows import (
    has_inferable_scoreboard_row,
    is_current_turn_score,
    iter_current_turn_scores,
)
from api.exceptions import CoreAPIError
from api.models.game import TurnInfo
from api.models.player import Player, Score, ScoreChangeSource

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


def normalize_scoreboard(
    turn: TurnInfo,
    load_prior_turn: Callable[[], TurnInfo | None],
) -> TurnInfo:
    """Return ``turn`` with an omitting board's change columns derived from the prior turn.

    ``load_prior_turn`` returns the raw stored turn ``prior_chain_turn(settings, T)``,
    or None when it is not stored; it is called only when the board normalizes and
    omits its change columns. Otherwise ``turn`` is returned as is. The input is
    never mutated: rewritten rows are new ``Score`` objects in a new ``TurnInfo``.
    """
    if not board_normalizes(turn) or not board_omits_change_columns(turn):
        return turn
    prior_turn = load_prior_turn()
    prior_rows = {} if prior_turn is None else _prior_rows_by_owner(turn, prior_turn)
    players_by_id = {player.id: player for player in turn.players}
    return replace(
        turn,
        scores=[
            _normalized_row(score, prior_rows, players_by_id, turn)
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
    players_by_id: dict[int, Player],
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
    owner = players_by_id.get(score.ownerid)
    if prior_rows and owner is not None and _totals_at_baseline(score, owner, turn):
        return replace(score, change_source=ScoreChangeSource.JOINED)
    return replace(score, change_source=ScoreChangeSource.UNKNOWN)


def _totals_at_baseline(score: Score, owner: Player, turn: TurnInfo) -> bool:
    """Warship, freighter, planet, starbase and military totals equal the starting baseline.

    Priority points are excluded: an open-slot joiner can show points on its first row.
    """
    baseline = homeworld_starting_baseline(owner, turn.settings)
    return (
        score.capitalships == baseline.capitalships
        and score.freighters == baseline.freighters
        and score.planets == baseline.planets
        and score.starbases == baseline.starbases
        and score.militaryscore == baseline.militaryscore
    )
