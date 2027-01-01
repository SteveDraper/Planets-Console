"""Visibility region kinds and their scan origins.

Game-domain rules for the Visibility analytic. Origins are the viewpoint
player plus Share Intel partners. Nebula ``V(P)`` / Nebula Scanner modulation
applies to every kind except minefield detection, which is ideal disks only
(nebulae do not shrink mine detect range).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from api.concepts.diplomacy import share_intel_partner_ids
from api.concepts.hull_abilities import hull_has_nebula_scanner
from api.concepts.map_region_coverage import CoverageOrigin
from api.concepts.ship_missions import (
    is_mine_sweep_mission,
    is_sensor_sweep_or_bioscan_mission,
)
from api.models.components import Hull
from api.models.game import GameSettings, TurnInfo
from api.models.planet import Planet
from api.models.player import Relation
from api.models.ship import Ship

# Host "Sensor mission range" default when no GameSettings field exists.
DEFAULT_SENSOR_MISSION_RANGE_LY = 200.0

# Host "Minefield detect range" default (Nu SweepMines uses 200; no turn settings key).
DEFAULT_MINEFIELD_DETECT_RANGE_LY = 200.0


class VisibilityRegionKind(StrEnum):
    """Wire id of each visibility region kind."""

    SHIP_SCAN = "ship-scan"
    ACTIVE_SENSOR_SWEEP = "active-sensor-sweep"
    POTENTIAL_SENSOR_SWEEP = "potential-sensor-sweep"
    ACTIVE_MINEFIELD_DETECT = "active-minefield-detect"
    POTENTIAL_MINEFIELD_DETECT = "potential-minefield-detect"
    WORMHOLE_SCAN = "wormhole-scan"
    PLANET_SCAN = "planet-scan"


def is_planet_visibility_limited(settings: GameSettings) -> bool:
    """Whether a player may be unable to see some planets on the map."""
    map_diagonal = math.hypot(settings.mapwidth, settings.mapheight)
    return not settings.allplanetsvisible and settings.planetscanrange < map_diagonal


def visibility_owner_ids(
    viewpoint_player_id: int,
    relations: Iterable[Relation],
) -> frozenset[int]:
    """Viewpoint plus Share Intel (or Full Alliance) partners."""
    return frozenset({viewpoint_player_id}) | share_intel_partner_ids(
        relations, viewpoint_player_id
    )


def _hull_by_id(hulls: Sequence[Hull]) -> dict[int, Hull]:
    return {hull.id: hull for hull in hulls}


def _ship_origins(
    ships: Sequence[Ship],
    hulls: Sequence[Hull],
    owner_ids: frozenset[int],
    *,
    base_range: float,
    mission_predicate: Callable[[int], bool] | None = None,
    apply_nebula_scanner: bool = True,
) -> list[CoverageOrigin]:
    hull_map = _hull_by_id(hulls)
    origins: list[CoverageOrigin] = []
    for ship in ships:
        if ship.ownerid not in owner_ids:
            continue
        if mission_predicate is not None and not mission_predicate(ship.mission):
            continue
        hull = hull_map.get(ship.hullid)
        has_scanner = apply_nebula_scanner and hull is not None and hull_has_nebula_scanner(hull)
        origins.append(
            CoverageOrigin(
                x=ship.x,
                y=ship.y,
                base_range=base_range,
                has_nebula_scanner=has_scanner,
            )
        )
    return origins


def _planet_and_ship_scan_origins(
    planets: Sequence[Planet],
    ships: Sequence[Ship],
    hulls: Sequence[Hull],
    owner_ids: frozenset[int],
    *,
    base_range: float,
) -> list[CoverageOrigin]:
    """Planet and ship origins at ``base_range`` (no separate starbase origins)."""
    origins: list[CoverageOrigin] = []
    for planet in planets:
        if planet.ownerid in owner_ids:
            origins.append(CoverageOrigin(x=planet.x, y=planet.y, base_range=base_range))
    origins.extend(
        _ship_origins(
            ships,
            hulls,
            owner_ids,
            base_range=base_range,
            apply_nebula_scanner=True,
        )
    )
    return origins


def ship_scan_origins(
    planets: Sequence[Planet],
    ships: Sequence[Ship],
    hulls: Sequence[Hull],
    owner_ids: frozenset[int],
    *,
    ship_scan_range: float,
) -> list[CoverageOrigin]:
    """Planet and ship origins at ship-scan range (no separate starbase origins)."""
    return _planet_and_ship_scan_origins(
        planets,
        ships,
        hulls,
        owner_ids,
        base_range=ship_scan_range,
    )


def planet_scan_origins(
    planets: Sequence[Planet],
    ships: Sequence[Ship],
    hulls: Sequence[Hull],
    owner_ids: frozenset[int],
    *,
    planet_scan_range: float,
) -> list[CoverageOrigin]:
    """Planet and ship origins at planet-scan range (viewpoint + Share Intel owners).

    Same origin set as ship-scan. Nebula Scanner still floors ship reach inside density.
    """
    return _planet_and_ship_scan_origins(
        planets,
        ships,
        hulls,
        owner_ids,
        base_range=planet_scan_range,
    )


def active_sensor_sweep_origins(
    ships: Sequence[Ship],
    hulls: Sequence[Hull],
    owner_ids: frozenset[int],
    *,
    sensor_mission_range: float,
) -> list[CoverageOrigin]:
    """Ships currently on Sensor Sweep / Bioscan (mission id 4)."""
    return _ship_origins(
        ships,
        hulls,
        owner_ids,
        base_range=sensor_mission_range,
        mission_predicate=is_sensor_sweep_or_bioscan_mission,
        apply_nebula_scanner=True,
    )


def potential_sensor_sweep_origins(
    ships: Sequence[Ship],
    hulls: Sequence[Hull],
    owner_ids: frozenset[int],
    *,
    sensor_mission_range: float,
) -> list[CoverageOrigin]:
    """Ships that could Sensor Sweep, plus bioscan hulls (Bioscan instead).

    v1: every owned ship in scope is eligible (bioscan hulls use the same
    mission id; non-bioscan hulls could set Sensor Sweep).
    """
    return _ship_origins(
        ships,
        hulls,
        owner_ids,
        base_range=sensor_mission_range,
        apply_nebula_scanner=True,
    )


def active_minefield_detect_origins(
    ships: Sequence[Ship],
    hulls: Sequence[Hull],
    owner_ids: frozenset[int],
    *,
    minefield_detect_range: float,
) -> list[CoverageOrigin]:
    """Ships currently on Mine Sweep (mission id 1)."""
    return _ship_origins(
        ships,
        hulls,
        owner_ids,
        base_range=minefield_detect_range,
        mission_predicate=is_mine_sweep_mission,
        apply_nebula_scanner=False,
    )


def potential_minefield_detect_origins(
    ships: Sequence[Ship],
    hulls: Sequence[Hull],
    owner_ids: frozenset[int],
    *,
    minefield_detect_range: float,
) -> list[CoverageOrigin]:
    """Ships that could set Mine Sweep (any starship per Nu help)."""
    return _ship_origins(
        ships,
        hulls,
        owner_ids,
        base_range=minefield_detect_range,
        apply_nebula_scanner=False,
    )


@dataclass(frozen=True)
class VisibilityRegionSpec:
    """Rules for one visibility region kind.

    ``origins`` takes the turn and the player ids whose units count, and returns
    scan origins at the kind's range. ``fill_color`` is the wire default; the SPA
    may override it with client preferences. ``is_available`` tells whether the
    kind means anything under a game's settings; one that does not covers nothing.
    ``is_cumulative_capable`` tells whether the kind's coverage is also added up
    over turns.
    """

    kind: VisibilityRegionKind
    origins: Callable[[TurnInfo, frozenset[int]], list[CoverageOrigin]]
    is_nebula_modulated: bool
    fill_color: str
    is_available: Callable[[GameSettings], bool] = lambda settings: True
    is_cumulative_capable: bool = False


# Row order is paint order: planet-scan and ship-scan under potentials under actives.
VISIBILITY_REGION_SPECS: tuple[VisibilityRegionSpec, ...] = (
    VisibilityRegionSpec(
        kind=VisibilityRegionKind.PLANET_SCAN,
        origins=lambda turn, owner_ids: planet_scan_origins(
            turn.planets,
            turn.ships,
            turn.hulls,
            owner_ids,
            planet_scan_range=float(turn.settings.planetscanrange),
        ),
        is_nebula_modulated=True,
        fill_color="#a3e635",
        is_available=is_planet_visibility_limited,
        is_cumulative_capable=True,
    ),
    VisibilityRegionSpec(
        kind=VisibilityRegionKind.SHIP_SCAN,
        origins=lambda turn, owner_ids: ship_scan_origins(
            turn.planets,
            turn.ships,
            turn.hulls,
            owner_ids,
            ship_scan_range=float(turn.settings.shipscanrange),
        ),
        is_nebula_modulated=True,
        fill_color="#38bdf8",
    ),
    VisibilityRegionSpec(
        kind=VisibilityRegionKind.POTENTIAL_SENSOR_SWEEP,
        origins=lambda turn, owner_ids: potential_sensor_sweep_origins(
            turn.ships,
            turn.hulls,
            owner_ids,
            sensor_mission_range=DEFAULT_SENSOR_MISSION_RANGE_LY,
        ),
        is_nebula_modulated=True,
        fill_color="#fbbf24",
    ),
    VisibilityRegionSpec(
        kind=VisibilityRegionKind.POTENTIAL_MINEFIELD_DETECT,
        origins=lambda turn, owner_ids: potential_minefield_detect_origins(
            turn.ships,
            turn.hulls,
            owner_ids,
            minefield_detect_range=DEFAULT_MINEFIELD_DETECT_RANGE_LY,
        ),
        is_nebula_modulated=False,
        fill_color="#fb7185",
    ),
    VisibilityRegionSpec(
        kind=VisibilityRegionKind.ACTIVE_SENSOR_SWEEP,
        origins=lambda turn, owner_ids: active_sensor_sweep_origins(
            turn.ships,
            turn.hulls,
            owner_ids,
            sensor_mission_range=DEFAULT_SENSOR_MISSION_RANGE_LY,
        ),
        is_nebula_modulated=True,
        fill_color="#a78bfa",
    ),
    VisibilityRegionSpec(
        kind=VisibilityRegionKind.WORMHOLE_SCAN,
        origins=lambda turn, owner_ids: active_sensor_sweep_origins(
            turn.ships,
            turn.hulls,
            owner_ids,
            sensor_mission_range=float(turn.settings.wormholescanrange),
        ),
        is_nebula_modulated=True,
        fill_color="#f97316",
        is_cumulative_capable=True,
    ),
    VisibilityRegionSpec(
        kind=VisibilityRegionKind.ACTIVE_MINEFIELD_DETECT,
        origins=lambda turn, owner_ids: active_minefield_detect_origins(
            turn.ships,
            turn.hulls,
            owner_ids,
            minefield_detect_range=DEFAULT_MINEFIELD_DETECT_RANGE_LY,
        ),
        is_nebula_modulated=False,
        fill_color="#34d399",
    ),
)


def available_region_kinds(settings: GameSettings) -> tuple[VisibilityRegionKind, ...]:
    """The region kinds that mean anything under ``settings``, in paint order."""
    return tuple(spec.kind for spec in VISIBILITY_REGION_SPECS if spec.is_available(settings))
