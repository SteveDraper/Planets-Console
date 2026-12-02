"""A memory backend holding the sample game's info and host turns 110 to 112."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path

from api.errors import NotFoundError
from api.models.game import TurnInfo
from api.serialization.turn import turn_info_from_json
from api.storage.memory_asset import MemoryAssetBackend

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"
SAMPLE_GAME_ID = 628580
SAMPLE_PERSPECTIVE = 1


def memory_backend_with_sample_turns() -> MemoryAssetBackend:
    """The sample game's info, its turn 111, and copies of it as turns 110 and 112."""
    backend = MemoryAssetBackend(initial={})
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        backend.put(f"games/{SAMPLE_GAME_ID}/info", json.load(handle))
    with open(ASSETS_DIR / "turn_sample.json") as handle:
        turn_rst = json.load(handle)
    backend.put(f"games/{SAMPLE_GAME_ID}/{SAMPLE_PERSPECTIVE}/turns/111", turn_rst)
    for turn_number in (110, 112):
        copied = copy.deepcopy(turn_rst)
        copied["settings"]["turn"] = turn_number
        copied["game"]["turn"] = turn_number
        backend.put(f"games/{SAMPLE_GAME_ID}/{SAMPLE_PERSPECTIVE}/turns/{turn_number}", copied)
    return backend


def sample_turn_loader(backend: MemoryAssetBackend) -> Callable[[int], TurnInfo | None]:
    """Load one of the sample game's stored turns, or None when it is not stored."""

    def load_turn(turn_number: int) -> TurnInfo | None:
        try:
            data = backend.get(f"games/{SAMPLE_GAME_ID}/{SAMPLE_PERSPECTIVE}/turns/{turn_number}")
        except NotFoundError:
            return None
        return turn_info_from_json(data)

    return load_turn
