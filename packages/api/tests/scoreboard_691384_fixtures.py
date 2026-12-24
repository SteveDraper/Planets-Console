"""Game 691384 turns 3, 4, 8, 12 and 18, trimmed, as raw documents and stored turns.

Turn 4 omits its scoreboard change columns. Turn 3 is the first reliable turn N of
the game's accelerated start (N = 3), so turn 4 normalizes against it. Player 4
joined an open slot and has no turn 3 row; player 5 is the viewpoint.

On turn 8 player 1 (Federation) shows warships +1, freighters -1, one starbase and
PP +0: the idle-dock lattice implies one build, and the freighter column shows the
one departure.

On turn 12 player 8 (Evil Empire) shows freighters -1: its starting freighter, ship 8,
is now owned by player 3, who shows freighters +1. The turn keeps every scoreboard
row, the Evil Empire's sighted ships (warships 4, 23, 52, 59, 65; freighters 30 and
44, large deep space freighters, and 80, a medium deep space freighter), ship 8, and
the two freighter hulls.

On turn 18 player 2 (Lizard) shows warships +2 with one starbase and PP +0: one build
and one arrival. Player 9 is flat with one build, so one departure is hidden and may be
a warship. Player 7 shows freighters -1 with no build, so its departure is a freighter.
Player 11 shows freighters +1, which its own one build explains.

Turns 3, 4, 8 and 18 carry no component catalogs. ``3_player_2_components.json`` holds
turn 3's beams, engines and torpedoes, and the hulls player 2 can build.
``8_player_1_components.json`` holds turn 8's beams, engines and torpedoes, and the
hulls player 1 can build.
"""

from __future__ import annotations

import json
from pathlib import Path

from api.analytics.military_score_inference.models import InferenceObservation, InferenceResult
from api.models.game import TurnInfo
from api.serialization.turn import turn_info_from_json
from api.services.stored_turn_info_reader import StoredTurnInfoReader, turn_store_key
from api.storage.base import StorageBackend
from api.storage.memory_asset import MemoryAssetBackend

from tests.inference_observation_helpers import reported_row_observation

GAME_ID = 691384
PERSPECTIVE = 5
PRIOR_TURN = 3
OMITTING_TURN = 4
FREIGHTER_LOSS_TURN = 8
FREIGHTER_LOSS_PLAYER_ID = 1
FREIGHTER_HANDOVER_TURN = 12
FREIGHTER_HANDOVER_PLAYER_ID = 8
FREIGHTER_HANDOVER_RECIPIENT_ID = 3
WARSHIP_ARRIVAL_TURN = 18
WARSHIP_ARRIVAL_PLAYER_ID = 2
WARSHIP_ARRIVAL_DONOR_ID = 9
FREIGHTER_DEPARTURE_PLAYER_ID = 7
FREIGHTER_BUILDER_PLAYER_ID = 11
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "scoreboard_691384"


def turn_document_691384(turn_number: int) -> dict:
    with open(FIXTURE_DIR / f"{turn_number}.json") as handle:
        return json.load(handle)


def raw_turn_691384(turn_number: int) -> TurnInfo:
    """The stored document decoded as is, without normalization."""
    return turn_info_from_json(turn_document_691384(turn_number))


def _player_2_component_catalogs() -> dict:
    with open(FIXTURE_DIR / "3_player_2_components.json") as handle:
        return json.load(handle)


def prior_turn_691384_with_player_2_components() -> TurnInfo:
    """Turn 3 with the component catalogs player 2's build inference solves with.

    The document has no races, so inference enables every hull in the catalog.
    """
    return turn_info_from_json(turn_document_691384(PRIOR_TURN) | _player_2_component_catalogs())


def omitting_turn_691384_with_player_2_components() -> TurnInfo:
    """Turn 4 normalized against turn 3, with turn 3's component catalogs for player 2.

    The document has no races, so inference enables every hull in the catalog.
    """
    storage = MemoryAssetBackend(initial={})
    store_turn_691384(storage, PRIOR_TURN)
    storage.put(
        turn_store_key(GAME_ID, PERSPECTIVE, OMITTING_TURN),
        turn_document_691384(OMITTING_TURN) | _player_2_component_catalogs(),
    )
    return StoredTurnInfoReader(storage).get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN)


def is_explained_by_the_mark_4_cruiser(result: InferenceResult, *, mark_4_id: int) -> bool:
    """Whether a player 2 result holds the cruiser its Mark 4 launchers loaded with 20 torpedoes."""
    cruiser = (
        "Build Lizard Class Cruiser: 2x Transwarp Drive, 4x Heavy Blaster, "
        "3x Mark 4 Photon launchers"
    )
    return any(
        [(build.label, build.count) for build in solution.ship_builds] == [(cruiser, 1)]
        and {action.action_id: action.count for action in solution.actions}
        == {f"ship_torps_loaded_{mark_4_id}": 20}
        for solution in result.solutions
    )


def freighter_loss_turn_691384_with_player_1_components() -> TurnInfo:
    """Turn 8 with the component catalogs player 1's build inference solves with.

    The document has no races, so inference enables every hull in the catalog.
    """
    with open(FIXTURE_DIR / "8_player_1_components.json") as handle:
        component_catalogs = json.load(handle)
    return turn_info_from_json(turn_document_691384(FREIGHTER_LOSS_TURN) | component_catalogs)


def freighter_loss_observation_691384(turn: TurnInfo) -> InferenceObservation:
    """Player 1's observation on the turn 8 document, or a copy with edited scores."""
    score = next(score for score in turn.scores if score.ownerid == FREIGHTER_LOSS_PLAYER_ID)
    return reported_row_observation(score, turn)


def store_turn_691384(storage: StorageBackend, turn_number: int) -> None:
    storage.put(
        turn_store_key(GAME_ID, PERSPECTIVE, turn_number), turn_document_691384(turn_number)
    )
