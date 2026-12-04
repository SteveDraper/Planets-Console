"""Shared GameInfo payload builders over the stored sample asset.

The sample is game 628580: accelerated start N=3, closed (``game.turn`` 111), with
every ``players[].turn`` frozen at 3. ``accelerated_game_info_json`` reshapes it, for
example into a 691384-shaped open game (``game.turn`` 1, players on turns 2..N).
"""

import copy
import json
from pathlib import Path
from typing import Any

from api.models.game import GameInfo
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
