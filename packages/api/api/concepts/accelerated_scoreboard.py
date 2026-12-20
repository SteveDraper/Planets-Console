"""Accelerated-start scoreboard helpers safe for compute-plane imports.

During accelerated start (``settings.acceleratedturns`` = N), scoreboard rows on
turns 1..N-1 are not filled in correctly. The first reliable score row is on
host turn N.

On turn N the row shows **current totals** and **deltas for host turn N-1 only**
(not cumulative over the accelerated window). Example (N=3, one starting
freighter): a freighter built on host turn 1 and a warship on host turn 2 appears
as ``Freighters 2 (+0)``, ``Military 1 (+1)`` -- the ``+0`` is relative to
inferred turn-2 totals (2 freighters already), while turn-1 freighter construction
is recovered by comparing inferred turn N-1 counts to the turn-1 baseline.

The first reliable row therefore splits into two inference segments: the
reported host turn (N-1) and the accelerated window before it. That split reads
the row's change columns, so it lives in ``api.concepts.accelerated_scoreboard_split``;
this module holds the predicates and baselines it builds on.

Also owns the non-accelerated opening reveal: turn 2 when ``acceleratedturns``
is 0. That row's change columns are deltas from an empty turn 1 board, so
callers subtract the homeworld baseline from the totals.
"""

from __future__ import annotations

from dataclasses import dataclass

from api.concepts.military_score import (
    PLANET_DEFENSE_POST_SCORE_DELTA_2X,
    STARBASE_DEFENSE_POST_SCORE_DELTA_2X,
    STARBASE_FIGHTER_SCORE_DELTA_2X,
)
from api.concepts.races import is_horwasp
from api.exceptions import CoreAPIError
from api.models.game import GameSettings, TurnInfo
from api.models.player import Player, Score, ScoreChangeSource

# Standard Planets.nu homeworld starbase starting inventory when ``homeworldhasstarbase``.
HOMEBASE_STARBASE_DEFENSE_POSTS = 100
HOMEBASE_STARBASE_FIGHTERS = 20
HOMEBASE_PLANET_DEFENSE_POSTS = 20
HOMEBASE_STARTING_FREIGHTERS = 1
# Medium Deep Space Freighter (Planets.nu standard homeworld starting ship).
HOMEBASE_STARTING_FREIGHTER_HULL_ID = 16
# Nu starter MDSF mounts a Transwarp Drive (tech 10); host engine id is 9.
HOMEBASE_STARTING_FREIGHTER_ENGINE_ID = 9
HOMEBASE_STARTING_CAPITAL_SHIPS = 0
HOMEBASE_STARTING_STARBASES = 1
HOMEBASE_STARTING_PLANETS = 1
HOMEBASE_STARTING_PRIORITY_POINTS = 0

# A ship built in host turn H first appears on turn H+1, and the first host turn is 1.
FIRST_BUILD_APPEARANCE_TURN = 2


class InvalidBuildAppearanceError(CoreAPIError):
    """An appearance range starts before any build can appear, or ends before it starts."""


@dataclass(frozen=True)
class AppearanceTurns:
    """Inclusive range of turns on which a ship's first appearance can fall.

    ``first`` is never before :data:`FIRST_BUILD_APPEARANCE_TURN` and never after ``last``.
    """

    first: int
    last: int

    def __post_init__(self) -> None:
        if self.first < FIRST_BUILD_APPEARANCE_TURN or self.first > self.last:
            raise InvalidBuildAppearanceError(
                f"Appearance turns {self.first}..{self.last} must start at or after turn "
                f"{FIRST_BUILD_APPEARANCE_TURN} and not end before they start"
            )

    @classmethod
    def single(cls, turn: int) -> AppearanceTurns:
        """The range holding only ``turn``."""
        return cls(first=turn, last=turn)


@dataclass(frozen=True)
class ScoreboardSnapshot:
    """Scoreboard totals used as a synthetic prior reference."""

    militaryscore: int
    capitalships: int
    freighters: int
    starbases: int
    planets: int
    prioritypoints: int


def accelerated_turn_count(settings: GameSettings) -> int:
    return max(0, settings.acceleratedturns)


def first_reliable_accelerated_scoreboard_turn(settings: GameSettings) -> int | None:
    """Scoreboard turn N when accelerated start is enabled; otherwise None."""
    accelerated = accelerated_turn_count(settings)
    return accelerated if accelerated > 0 else None


def accelerated_ensure_floor(settings: GameSettings, scope_turn: int) -> int:
    """Lowest turn ensure/fleet may require when targeting ``scope_turn``.

    Normal games and unreliable accelerated turns (``scope_turn < N``): turn 1.
    Once the target is at or above the first reliable scoreboard turn N, floor is
    N so missing/unreliable turns ``1..N-1`` are not required.

    Call sites compare directly: ``dep_turn < floor`` or ``turn == floor``.
    """
    accelerated = accelerated_turn_count(settings)
    if accelerated > 0 and scope_turn >= accelerated:
        return accelerated
    return 1


def prior_chain_turn(settings: GameSettings, turn: int) -> int | None:
    """The prior turn a chain scope at ``turn`` reads, or None when it has none.

    The prior is ``turn - 1``, except at or below ``accelerated_ensure_floor``:
    turn 1, and the first reliable scoreboard turn N of an accelerated game,
    start their chains. Inside the accelerated window (``turn < N``) the floor
    is 1, so those turns chain back to turn 1.
    """
    if turn <= accelerated_ensure_floor(settings, turn):
        return None
    return turn - 1


def accelerated_backfill_scoreboard_turns(settings: GameSettings) -> range:
    """Scoreboard turns whose rows backfill from the first reliable row N.

    These are the unreliable accelerated turns that show a host turn:
    ``2..N-1``, from :data:`FIRST_BUILD_APPEARANCE_TURN`. Row 1 shows no host
    turn, and a game without an accelerated start has none.
    """
    return range(FIRST_BUILD_APPEARANCE_TURN, accelerated_turn_count(settings))


def is_accelerated_backfill_scoreboard_turn(scoreboard_turn: int, settings: GameSettings) -> bool:
    """Whether this unreliable accelerated row is filled from the first reliable row's split.

    These are also the turns on which a build in the accelerated window can first appear.
    """
    return scoreboard_turn in accelerated_backfill_scoreboard_turns(settings)


def is_unreliable_accelerated_scoreboard_turn(turn_number: int, settings: GameSettings) -> bool:
    accelerated = accelerated_turn_count(settings)
    return accelerated > 0 and 1 <= turn_number < accelerated


def is_first_reliable_scoreboard_turn(turn_number: int, settings: GameSettings) -> bool:
    accelerated = accelerated_turn_count(settings)
    return accelerated > 0 and turn_number == accelerated


def board_totals_readable_for_starting_holds(settings: GameSettings, turn_number: int) -> bool:
    """Whether a turn's scoreboard totals may be read to follow starting-ship holds.

    Not on an unreliable accelerated turn (a micro-host snapshot), and not on turn 1
    of a game without an accelerated start, whose board is all zeros.
    """
    if is_unreliable_accelerated_scoreboard_turn(turn_number, settings):
        return False
    return not (turn_number == 1 and accelerated_turn_count(settings) == 0)


def is_non_accelerated_opening_reveal(turn_number: int, settings: GameSettings) -> bool:
    """True on turn 2 of a game with no accelerated start.

    Turn 1 score rows are zeros. Turn 2 change columns equal the totals, so they
    include the homeworld. Later turns report a normal prior-row delta.
    """
    return accelerated_turn_count(settings) == 0 and turn_number == 2


HORWASP_STARTING_SNAPSHOT = ScoreboardSnapshot(
    militaryscore=0,
    capitalships=HOMEBASE_STARTING_CAPITAL_SHIPS,
    freighters=HOMEBASE_STARTING_FREIGHTERS,
    starbases=0,
    planets=HOMEBASE_STARTING_PLANETS,
    prioritypoints=HOMEBASE_STARTING_PRIORITY_POINTS,
)


def homeworld_starting_baseline(player: Player, settings: GameSettings) -> ScoreboardSnapshot:
    """Homeworld baseline totals ``player`` starts with.

    Horwasps start with the homeworld and starting freighter but no starbase and
    no planet defense posts.
    """
    if is_horwasp(player.raceid):
        return HORWASP_STARTING_SNAPSHOT
    return starting_scoreboard_snapshot(settings)


def opening_reveal_baseline(score: Score, turn: TurnInfo) -> ScoreboardSnapshot | None:
    """Homeworld baseline the score owner starts with; None when the owner is off the roster."""
    for player in turn.players:
        if player.id == score.ownerid:
            return homeworld_starting_baseline(player, turn.settings)
    return None


def homeworld_starting_inventory_counts(settings: GameSettings) -> tuple[int, int]:
    """(freighters, warships) on the settings homeworld snapshot.

    Ship-id bounds use this per-player count. It is 0 when the snapshot has
    no starting ships. Opening-reveal seed counts can differ by owner; those
    come from ``homeworld_seed_counts``.
    """
    baseline = starting_scoreboard_snapshot(settings)
    return baseline.freighters, baseline.capitalships


def accelerated_start_max_ships_per_player(settings: GameSettings) -> int:
    """Most ships one player can have made by the end of accelerated host turn N-1.

    The settings homeworld snapshot's starting ships plus one build on each
    accelerated host turn ``1..N-1``. Assumes at most one build per accelerated
    move: a player starts with one starbase, the homeworld's, and a starbase builds
    one ship per turn. A game without an accelerated start adds no builds.
    """
    freighters, warships = homeworld_starting_inventory_counts(settings)
    return freighters + warships + max(0, accelerated_turn_count(settings) - 1)


@dataclass(frozen=True)
class HomeworldSeedCounts:
    """Ships to seed on a homeworld seed turn.

    ``sighting_fills_starting_freighter`` is true on the non-accelerated opening
    reveal and on a late joiner's first row (``JOINED``): an active built-turn-1
    starting-freighter hull already on the ledger fills that slot. It is false on
    the accelerated first-reliable row, where only a previously seeded row fills
    the slot.
    """

    freighters: int
    warships: int
    sighting_fills_starting_freighter: bool


def homeworld_seed_counts(score: Score, turn: TurnInfo) -> HomeworldSeedCounts | None:
    """Seed counts for this row, or None when it does not seed.

    A row seeds on the non-accelerated opening reveal, on the first reliable
    accelerated scoreboard turn, and on a late joiner's first row
    (``ScoreChangeSource.JOINED``). The opening reveal and a late joiner use the
    owner's baseline, so a Horwasp still has the starting freighter when the
    homeworld has no starbase, and a starter sighting fills that freighter slot.
    Accelerated seeding uses the settings snapshot and does not treat a sighting
    as the slot. An opening-reveal row whose owner is off the roster does not seed:
    its baseline is not known.
    """
    turn_number = turn.settings.turn
    if score.change_source is ScoreChangeSource.JOINED or is_non_accelerated_opening_reveal(
        turn_number, turn.settings
    ):
        baseline = opening_reveal_baseline(score, turn)
        if baseline is None:
            return None
        return HomeworldSeedCounts(
            freighters=baseline.freighters,
            warships=baseline.capitalships,
            sighting_fills_starting_freighter=True,
        )
    if is_first_reliable_scoreboard_turn(turn_number, turn.settings):
        freighters, warships = homeworld_starting_inventory_counts(turn.settings)
        return HomeworldSeedCounts(
            freighters=freighters,
            warships=warships,
            sighting_fills_starting_freighter=False,
        )
    return None


def homeworld_baseline_military_2x(settings: GameSettings) -> int:
    """Homeworld starting military score in 2x integer units (no per-component truncation)."""
    if not settings.homeworldhasstarbase:
        return 0
    return (
        STARBASE_DEFENSE_POST_SCORE_DELTA_2X * HOMEBASE_STARBASE_DEFENSE_POSTS
        + STARBASE_FIGHTER_SCORE_DELTA_2X * HOMEBASE_STARBASE_FIGHTERS
        + PLANET_DEFENSE_POST_SCORE_DELTA_2X * HOMEBASE_PLANET_DEFENSE_POSTS
    )


def starting_scoreboard_snapshot(settings: GameSettings) -> ScoreboardSnapshot:
    """Homeworld baseline totals at game start (turn 1) under normal Starmap settings."""
    if not settings.homeworldhasstarbase:
        return ScoreboardSnapshot(
            militaryscore=0,
            capitalships=HOMEBASE_STARTING_CAPITAL_SHIPS,
            freighters=0,
            starbases=0,
            planets=HOMEBASE_STARTING_PLANETS,
            prioritypoints=HOMEBASE_STARTING_PRIORITY_POINTS,
        )
    return ScoreboardSnapshot(
        militaryscore=homeworld_baseline_military_2x(settings) // 2,
        capitalships=HOMEBASE_STARTING_CAPITAL_SHIPS,
        freighters=HOMEBASE_STARTING_FREIGHTERS,
        starbases=HOMEBASE_STARTING_STARBASES,
        planets=HOMEBASE_STARTING_PLANETS,
        prioritypoints=HOMEBASE_STARTING_PRIORITY_POINTS,
    )


def cumulative_military_delta_2x(score: Score, settings: GameSettings) -> int:
    """Military score gained since homeworld baseline, in 2x integer units."""
    return 2 * score.militaryscore - homeworld_baseline_military_2x(settings)
