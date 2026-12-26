"""Component tables of a turn, as the keyword arguments the ship pricing helpers take."""

from api.concepts.turn_component_catalog import beams_by_id, engines_by_id, torpedos_by_id
from api.models.game import TurnInfo


def component_tables(turn: TurnInfo) -> dict[str, dict]:
    return {
        "engines_by_id": engines_by_id(turn),
        "beams_by_id": beams_by_id(turn),
        "torpedos_by_id": torpedos_by_id(turn),
    }
