"""JSON Schema of one departure receiver, shared by the scores and fleet export trees."""

from __future__ import annotations

from typing import Any

DEPARTURE_RECEIVER_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One player that may have received this row's departures of one class.",
    "properties": {
        "shipClass": {
            "type": "string",
            "enum": ["warship", "freighter"],
            "description": "Class of the departed ships.",
        },
        "playerId": {
            "type": "integer",
            "description": "Player that may have received them.",
        },
        "maxCount": {
            "type": "integer",
            "description": "Most ships of this class the player can have received.",
        },
        "sharedTotal": {
            "type": "integer",
            "description": (
                "Most ships the player can have received across both classes. Omitted "
                "when the per-class maxCount values are the only limit."
            ),
        },
    },
}
