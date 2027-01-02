"""Wormhole end knowledge on the map plane.

The host reports an end that the viewpoint has not seen as ``(0, 0)``. A wormhole with one
known end arrives as two records: the known end with an unknown target, and its partner
with an unknown entrance that targets the known end.
"""

from __future__ import annotations

from api.models.space import Wormhole

_UNKNOWN_END = (0, 0)


def wormhole_has_known_entrance(wormhole: Wormhole) -> bool:
    """True when the host reports where this record's entrance is."""
    return (wormhole.x, wormhole.y) != _UNKNOWN_END


def wormhole_has_known_target(wormhole: Wormhole) -> bool:
    """True when the host reports where this record's entrance leads."""
    return (wormhole.targetx, wormhole.targety) != _UNKNOWN_END
