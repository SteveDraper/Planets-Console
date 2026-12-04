"""Accelerated-start turn rules over GameInfo.

With ``settings.acceleratedturns`` = N, each player makes N solo moves with N-1
micro-hosts before the first full host processes move N. While that runs,
``game.turn`` stays below N and each player's ``players[].turn`` is the latest
turn that player can load. Once the first full host runs, ``game.turn`` reaches N
and ``players[].turn`` freezes, so it means nothing after that.

A player's turn N stored before the first full host (pre-host) is replaced by the
host-processed turn N, so a closed game supersedes it.
"""

from __future__ import annotations

from dataclasses import dataclass

from api.concepts.accelerated_scoreboard import first_reliable_accelerated_scoreboard_turn
from api.concepts.perspective import SPECTATOR_PERSPECTIVE
from api.models.game import GameInfo, GameSettings, TurnInfo


@dataclass(frozen=True)
class PerspectiveLatestTurn:
    """The latest turn one perspective of a game can load."""

    perspective: int
    turn: int


@dataclass(frozen=True)
class StoredTurnHeader:
    """The settings and host turn of one turn document."""

    settings: GameSettings
    game_turn: int

    @classmethod
    def of(cls, turn: TurnInfo) -> StoredTurnHeader:
        return cls(settings=turn.settings, game_turn=turn.game.turn)

    @property
    def is_pre_host(self) -> bool:
        """True when no host has processed this turn yet: ``game.turn`` trails ``settings.turn``.

        Turns 2..N-1 of accelerated start always are; turn N is until the first full host
        runs, which replaces it with the host-processed turn N.
        """
        return self.game_turn < self.settings.turn


def is_accelerated_start_open(info: GameInfo) -> bool:
    """True while accelerated start runs: N is set and the first full host has not run."""
    accelerated_turns = first_reliable_accelerated_scoreboard_turn(info.settings)
    return accelerated_turns is not None and info.game.turn < accelerated_turns


def _latest_turn(info: GameInfo, perspective: int, *, is_open: bool) -> int:
    if perspective == SPECTATOR_PERSPECTIVE or not is_open:
        return info.game.turn
    return info.players[perspective - 1].turn


def latest_turns_by_perspective(info: GameInfo) -> tuple[PerspectiveLatestTurn, ...]:
    """The latest loadable turn of the spectator and of every player slot, in slot order.

    The spectator's latest turn is ``game.turn``. A player's is ``players[].turn``
    while accelerated start is open, else ``game.turn``. Elimination does not lower it.
    """
    is_open = is_accelerated_start_open(info)
    return tuple(
        PerspectiveLatestTurn(perspective, _latest_turn(info, perspective, is_open=is_open))
        for perspective in range(SPECTATOR_PERSPECTIVE, len(info.players) + 1)
    )


def turnless_latest_turn(info: GameInfo, perspective: int) -> int | None:
    """The turn Planets.nu loadturn returns for ``perspective`` when sent no ``turn``.

    Turnless loads cover the spectator's latest turn, and a player's latest turn while
    accelerated start is open. Other turns load explicitly, so this is None for a
    player of a game whose accelerated start is closed or absent. ``perspective`` must
    be a valid slot of ``info``.
    """
    is_open = is_accelerated_start_open(info)
    if perspective != SPECTATOR_PERSPECTIVE and not is_open:
        return None
    return _latest_turn(info, perspective, is_open=is_open)


def supersedable_pre_host_turn(accelerated_turns: int) -> int | None:
    """The turn N, from ``settings.acceleratedturns``, whose pre-host document can be superseded.

    None when N is below 2: turn 1 is never pre-host, so a game without accelerated
    start, or with N of 1, has no pre-host turn N.
    """
    return accelerated_turns if accelerated_turns >= 2 else None


def superseded_pre_host_turn(info: GameInfo) -> int | None:
    """Turn N of an accelerated game whose accelerated start has closed, else None.

    A pre-host document stored at this turn is superseded by the host-processed turn N.
    """
    supersedable_turn = supersedable_pre_host_turn(info.settings.acceleratedturns)
    if supersedable_turn is None or is_accelerated_start_open(info):
        return None
    return supersedable_turn
