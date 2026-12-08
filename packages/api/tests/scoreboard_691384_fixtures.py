"""Game 691384 turns 3 and 4, trimmed, as raw documents and stored turns.

Turn 4 omits its scoreboard change columns. Turn 3 is the first reliable turn N of
the game's accelerated start (N = 3), so turn 4 normalizes against it. Player 4
joined an open slot and has no turn 3 row; player 5 is the viewpoint.

The turn documents carry no component catalogs. ``3_player_2_components.json`` holds
turn 3's beams, engines and torpedoes, and the hulls player 2 can build.
"""

from __future__ import annotations

import json
from pathlib import Path

from api.models.game import TurnInfo
from api.serialization.turn import turn_info_from_json
from api.services.stored_turn_info_reader import turn_store_key
from api.storage.base import StorageBackend

GAME_ID = 691384
PERSPECTIVE = 5
PRIOR_TURN = 3
OMITTING_TURN = 4
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "scoreboard_691384"


def turn_document_691384(turn_number: int) -> dict:
    with open(FIXTURE_DIR / f"{turn_number}.json") as handle:
        return json.load(handle)


def raw_turn_691384(turn_number: int) -> TurnInfo:
    """The stored document decoded as is, without normalization."""
    return turn_info_from_json(turn_document_691384(turn_number))


def prior_turn_691384_with_player_2_components() -> TurnInfo:
    """Turn 3 with the component catalogs player 2's build inference solves with.

    The document has no races, so inference enables every hull in the catalog.
    """
    with open(FIXTURE_DIR / "3_player_2_components.json") as handle:
        component_catalogs = json.load(handle)
    return turn_info_from_json(turn_document_691384(PRIOR_TURN) | component_catalogs)


def store_turn_691384(storage: StorageBackend, turn_number: int) -> None:
    storage.put(
        turn_store_key(GAME_ID, PERSPECTIVE, turn_number), turn_document_691384(turn_number)
    )
