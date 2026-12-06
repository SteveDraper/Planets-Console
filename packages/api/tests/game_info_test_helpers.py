"""Shared GameInfo and turn payload builders over the stored sample assets.

The sample is game 628580: accelerated start N=3, closed (``game.turn`` 111), with
every ``players[].turn`` frozen at 3. ``accelerated_game_info_json`` reshapes it, for
example into a 691384-shaped open game (``game.turn`` 1, players on turns 2..N).
``accelerated_turn_json`` reshapes the sample turn into a turn of such a game.
"""

import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from api.models.game import GameInfo, TurnInfo
from api.serialization.game import game_info_from_json

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"


def load_game_info_sample_json() -> dict[str, Any]:
    with open(ASSETS_DIR / "game_info_sample.json", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise TypeError("game_info_sample.json must be a JSON object")
    return payload


def accelerated_game_info_json(
    *,
    accelerated_turns: int,
    game_turn: int,
    player_turns: tuple[int, ...],
) -> dict[str, Any]:
    """The sample payload with N = ``accelerated_turns``, one player per ``player_turns`` entry."""
    payload = load_game_info_sample_json()
    template_players = payload["players"]
    players = []
    for index, turn in enumerate(player_turns):
        player = copy.deepcopy(template_players[index % len(template_players)])
        player["id"] = index + 1
        player["turn"] = turn
        players.append(player)
    payload["players"] = players
    payload["game"]["turn"] = game_turn
    payload["settings"]["turn"] = game_turn
    payload["settings"]["acceleratedturns"] = accelerated_turns
    return payload


def load_turn_sample_json() -> dict[str, Any]:
    with open(ASSETS_DIR / "turn_sample.json", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise TypeError("turn_sample.json must be a JSON object")
    return payload


def accelerated_turn_json(
    turn_rst: dict[str, Any],
    *,
    turn_number: int,
    game_turn: int,
    accelerated_turns: int,
) -> dict[str, Any]:
    """``turn_rst`` as turn ``turn_number``, host turn ``game_turn``, N = ``accelerated_turns``.

    A ``game_turn`` below ``turn_number`` makes it pre-host: a turn played during
    accelerated start, before the first full host. Score rows report ``game_turn``, as a
    stored pre-host turn carries the host turn's board.
    """
    rst = copy.deepcopy(turn_rst)
    rst["settings"]["turn"] = turn_number
    rst["settings"]["acceleratedturns"] = accelerated_turns
    rst["game"]["turn"] = game_turn
    for score in rst["scores"]:
        score["turn"] = game_turn
    return rst


def host_processed_turn_as(turn: TurnInfo, turn_number: int) -> TurnInfo:
    """``turn`` as host-processed turn ``turn_number``.

    Settings, game and every score row report ``turn_number``, as a turn the host
    has processed does.
    """
    return replace(
        turn,
        settings=replace(turn.settings, turn=turn_number),
        game=replace(turn.game, turn=turn_number),
        scores=[replace(score, turn=turn_number) for score in turn.scores],
    )


def stored_turn_stub_json(info: dict[str, Any], turn_number: int) -> dict[str, Any]:
    """A turn document of the game ``info`` describes, for tests that only list turns.

    A stub that does not decode, except at the game's accelerated turn N: stored checks
    and listings decode a stored turn N to tell whether it is a superseded pre-host
    turn, so that one is the host-processed sample turn.
    """
    game_id = info["game"]["id"]
    if turn_number == info["settings"]["acceleratedturns"]:
        rst = accelerated_turn_json(
            load_turn_sample_json(),
            turn_number=turn_number,
            game_turn=turn_number,
            accelerated_turns=turn_number,
        )
        rst["game"]["id"] = game_id
        return rst
    return {"settings": {"turn": turn_number}, "game": {"id": game_id, "turn": turn_number}}


def accelerated_game_info(
    *,
    accelerated_turns: int,
    game_turn: int,
    player_turns: tuple[int, ...],
) -> GameInfo:
    return game_info_from_json(
        accelerated_game_info_json(
            accelerated_turns=accelerated_turns,
            game_turn=game_turn,
            player_turns=player_turns,
        )
    )
