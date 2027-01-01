"""Tests for Visibility analytic coverage origins and map payload."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from api.analytics.visibility.compute import build_turn_coverage
from api.analytics.visibility.overlays import build_visibility_overlays
from api.analytics.visibility.serialization import (
    turn_coverage_from_json,
    turn_coverage_to_json,
)
from api.analytics.visibility.types import SINGLE_TURN_COVERAGE
from api.concepts.map_region_coverage import map_region_overlay_to_wire
from api.concepts.ship_missions import MINE_SWEEP_MISSION, SENSOR_SWEEP_MISSION
from api.concepts.visibility_coverage import (
    VISIBILITY_REGION_SPECS,
    VisibilityRegionKind,
    active_minefield_detect_origins,
    active_sensor_sweep_origins,
    available_region_kinds,
    is_planet_visibility_limited,
    planet_scan_origins,
    potential_minefield_detect_origins,
    potential_sensor_sweep_origins,
    ship_scan_origins,
    visibility_owner_ids,
)
from api.models.components import Hull
from api.models.game import TurnInfo
from api.models.player import Relation
from api.models.ship import Ship
from api.models.space import Nebula
from api.serialization.turn import turn_info_from_json

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"
_RECORDED_REGION_OVERLAYS = json.loads(
    (Path(__file__).parent / "fixtures/visibility/recorded_region_overlays.json").read_text(
        encoding="utf-8"
    )
)


@pytest.fixture
def sample_turn():
    with open(ASSETS_DIR / "turn_sample.json") as f:
        return turn_info_from_json(json.load(f))


def _hull(*, hull_id: int, special: str = "") -> Hull:
    return Hull(
        id=hull_id,
        name=f"Hull {hull_id}",
        tritanium=0,
        duranium=0,
        molybdenum=0,
        fueltank=0,
        crew=0,
        engines=1,
        mass=0,
        techlevel=1,
        cargo=0,
        fighterbays=0,
        launchers=0,
        beams=0,
        cancloak=False,
        cost=0,
        special=special,
        description="",
        advantage=0,
        isbase=False,
        dur=0,
        tri=0,
        mol=0,
        mc=0,
        parentid=0,
        academy=False,
    )


def test_visibility_owner_ids_includes_share_intel_partners(sample_turn):
    viewpoint = sample_turn.player.id
    # Baseline sample has no Share Intel partners.
    assert visibility_owner_ids(viewpoint, sample_turn.relations) == frozenset({viewpoint})

    relations = list(sample_turn.relations)
    relations[0] = replace(relations[0], relationto=3, relationfrom=1)
    owners = visibility_owner_ids(viewpoint, relations)
    assert owners == frozenset({viewpoint, relations[0].playertoid})


def test_ship_scan_origins_planets_and_ships_only(sample_turn):
    owners = frozenset({sample_turn.player.id})
    origins = ship_scan_origins(
        sample_turn.planets,
        sample_turn.ships,
        sample_turn.hulls,
        owners,
        ship_scan_range=300,
    )
    owned_planets = [p for p in sample_turn.planets if p.ownerid in owners]
    owned_ships = [s for s in sample_turn.ships if s.ownerid in owners]
    assert len(origins) == len(owned_planets) + len(owned_ships)
    assert all(o.base_range == 300 for o in origins)


def test_planet_scan_origins_uses_planetscanrange(sample_turn):
    owners = frozenset({sample_turn.player.id})
    origins = planet_scan_origins(
        sample_turn.planets,
        sample_turn.ships,
        sample_turn.hulls,
        owners,
        planet_scan_range=400,
    )
    ship_origins = ship_scan_origins(
        sample_turn.planets,
        sample_turn.ships,
        sample_turn.hulls,
        owners,
        ship_scan_range=300,
    )
    assert len(origins) == len(ship_origins)
    assert all(o.base_range == 400 for o in origins)


def _ship(
    *,
    ship_id: int,
    ownerid: int,
    hullid: int,
    mission: int,
    x: int,
    y: int,
) -> Ship:
    return Ship(
        id=ship_id,
        friendlycode="aaa",
        name=f"S{ship_id}",
        warp=0,
        x=x,
        y=y,
        beams=0,
        bays=0,
        torps=0,
        mission=mission,
        mission1target=0,
        mission2target=0,
        enemy=0,
        damage=0,
        crew=0,
        clans=0,
        neutronium=0,
        tritanium=0,
        duranium=0,
        molybdenum=0,
        supplies=0,
        ammo=0,
        megacredits=0,
        transferclans=0,
        transferneutronium=0,
        transferduranium=0,
        transfertritanium=0,
        transfermolybdenum=0,
        transfersupplies=0,
        transferammo=0,
        transfermegacredits=0,
        transfertargetid=0,
        transfertargettype=0,
        targetx=x,
        targety=y,
        mass=100,
        heading=0,
        turn=1,
        turnkilled=0,
        beamid=0,
        engineid=1,
        hullid=hullid,
        ownerid=ownerid,
        torpedoid=0,
        experience=0,
        infoturn=1,
        podhullid=0,
        podcargo=0,
        goal=0,
        goaltarget=0,
        goaltarget2=0,
    )


def test_active_vs_potential_sensor_sweep_origins():
    hulls = [
        _hull(hull_id=1),
        _hull(hull_id=9, special="Bioscan - Will detect 20%"),
        _hull(hull_id=27, special="Nebula Scanner - up to 100ly"),
    ]
    ships = [
        _ship(ship_id=1, ownerid=8, hullid=1, mission=0, x=10, y=10),
        _ship(ship_id=2, ownerid=8, hullid=9, mission=SENSOR_SWEEP_MISSION, x=20, y=20),
        _ship(ship_id=3, ownerid=8, hullid=27, mission=SENSOR_SWEEP_MISSION, x=30, y=30),
        _ship(ship_id=4, ownerid=2, hullid=1, mission=SENSOR_SWEEP_MISSION, x=40, y=40),
    ]
    owners = frozenset({8})
    active = active_sensor_sweep_origins(ships, hulls, owners, sensor_mission_range=200)
    potential = potential_sensor_sweep_origins(ships, hulls, owners, sensor_mission_range=200)
    assert len(active) == 2
    assert {(o.x, o.y) for o in active} == {(20, 20), (30, 30)}
    assert any(o.has_nebula_scanner for o in active)
    assert len(potential) == 3
    assert all(o.base_range == 200 for o in potential)


def test_active_vs_potential_minefield_detect_origins():
    hulls = [_hull(hull_id=1), _hull(hull_id=27, special="Nebula Scanner - up to 100ly")]
    ships = [
        _ship(ship_id=1, ownerid=8, hullid=1, mission=0, x=10, y=10),
        _ship(ship_id=2, ownerid=8, hullid=27, mission=MINE_SWEEP_MISSION, x=20, y=20),
        _ship(ship_id=3, ownerid=2, hullid=1, mission=MINE_SWEEP_MISSION, x=40, y=40),
    ]
    owners = frozenset({8})
    active = active_minefield_detect_origins(ships, hulls, owners, minefield_detect_range=200)
    potential = potential_minefield_detect_origins(ships, hulls, owners, minefield_detect_range=200)
    assert len(active) == 1
    assert active[0].x == 20 and active[0].y == 20
    assert active[0].has_nebula_scanner is False
    assert len(potential) == 2
    assert all(o.base_range == 200 for o in potential)
    assert all(o.has_nebula_scanner is False for o in potential)


def test_every_region_kind_has_exactly_one_spec():
    assert sorted(spec.kind for spec in VISIBILITY_REGION_SPECS) == sorted(VisibilityRegionKind)


def _with_settings(turn: TurnInfo, **settings: object) -> TurnInfo:
    return replace(turn, settings=replace(turn.settings, **settings))


def _disks(turn: TurnInfo, kind: VisibilityRegionKind) -> set[tuple[int, int, float]]:
    coverage = build_turn_coverage(turn, turn.settings.turn).coverages[kind]
    return {(disk.x, disk.y, disk.radius) for disk in coverage.disks}


def _sweeping_turn(sample_turn: TurnInfo) -> TurnInfo:
    """One plain hull on Sensor Sweep, one Bioscan hull on Bioscan, one idle ship."""
    owner_id = sample_turn.player.id
    return replace(
        sample_turn,
        hulls=[_hull(hull_id=1), _hull(hull_id=9, special="Bioscan - Will detect 20%")],
        ships=[
            _ship(
                ship_id=1, ownerid=owner_id, hullid=1, mission=SENSOR_SWEEP_MISSION, x=2000, y=2000
            ),
            _ship(
                ship_id=2, ownerid=owner_id, hullid=9, mission=SENSOR_SWEEP_MISSION, x=2500, y=2000
            ),
            _ship(ship_id=3, ownerid=owner_id, hullid=1, mission=0, x=1500, y=2000),
        ],
    )


def test_wormhole_scan_covers_sweeping_and_bioscan_ships_at_the_game_range(sample_turn):
    turn = _with_settings(_sweeping_turn(sample_turn), wormholescanrange=130)

    assert _disks(turn, VisibilityRegionKind.WORMHOLE_SCAN) == {
        (2000, 2000, 130.0),
        (2500, 2000, 130.0),
    }
    assert _disks(turn, VisibilityRegionKind.ACTIVE_SENSOR_SWEEP) == {
        (2000, 2000, 200.0),
        (2500, 2000, 200.0),
    }


def test_planet_scan_covers_the_ship_scan_origins_at_the_game_range(sample_turn):
    turn = _with_settings(sample_turn, planetscanrange=400)

    planet_scan = _disks(turn, VisibilityRegionKind.PLANET_SCAN)

    assert planet_scan
    assert planet_scan == {
        (x, y, 400.0) for x, y, _radius in _disks(turn, VisibilityRegionKind.SHIP_SCAN)
    }


@pytest.mark.parametrize(
    "kind", [VisibilityRegionKind.WORMHOLE_SCAN, VisibilityRegionKind.PLANET_SCAN]
)
def test_a_nebula_reduces_the_new_kinds_and_a_nebula_scanner_limits_the_loss(sample_turn, kind):
    owner_id = sample_turn.player.id
    dense_nebula = Nebula(id=1, x=2000, y=2000, radius=150, intensity=1000)

    def covered_cells(hull: Hull) -> int:
        ship = _ship(
            ship_id=1,
            ownerid=owner_id,
            hullid=hull.id,
            mission=SENSOR_SWEEP_MISSION,
            x=2000,
            y=2000,
        )
        turn = _with_settings(
            replace(sample_turn, planets=[], ships=[ship], hulls=[hull], nebulas=[dense_nebula]),
            wormholescanrange=100,
            planetscanrange=100,
        )
        patches = build_turn_coverage(turn, turn.settings.turn).coverages[kind].patches
        return sum(run.length for patch in patches for run in patch.coverage_rle if run.covered)

    with_scanner = covered_cells(_hull(hull_id=27, special="Nebula Scanner - up to 100ly"))
    without_scanner = covered_cells(_hull(hull_id=1))
    assert 0 < without_scanner < with_scanner


@pytest.mark.parametrize(
    ("planet_scan_range", "all_planets_visible", "is_limited"),
    [
        (4999, False, True),
        (5000, False, False),
        (5001, False, False),
        (4999, True, False),
    ],
)
def test_planet_visibility_is_limited_below_the_map_diagonal(
    sample_turn, planet_scan_range, all_planets_visible, is_limited
):
    turn = _with_settings(
        sample_turn,
        mapwidth=3000,
        mapheight=4000,
        planetscanrange=planet_scan_range,
        allplanetsvisible=all_planets_visible,
    )

    assert is_planet_visibility_limited(turn.settings) is is_limited
    assert set(VisibilityRegionKind) - set(available_region_kinds(turn.settings)) == (
        set() if is_limited else {VisibilityRegionKind.PLANET_SCAN}
    )
    assert bool(_disks(turn, VisibilityRegionKind.PLANET_SCAN)) is is_limited


def test_overlays_follow_paint_order(sample_turn):
    # Put ships on Sensor Sweep and Mine Sweep so active kinds are non-empty.
    ships = list(sample_turn.ships)
    owned = [s for s in ships if s.ownerid == sample_turn.player.id]
    assert len(owned) >= 2
    ships[ships.index(owned[0])] = replace(owned[0], mission=SENSOR_SWEEP_MISSION)
    ships[ships.index(owned[1])] = replace(owned[1], mission=MINE_SWEEP_MISSION)
    turn = replace(sample_turn, ships=ships)

    turn = _with_settings(turn, planetscanrange=400)

    overlays = build_visibility_overlays(
        SINGLE_TURN_COVERAGE, build_turn_coverage(turn, turn.settings.turn)
    )
    assert [overlay.kind for overlay in overlays] == [
        VisibilityRegionKind.PLANET_SCAN,
        VisibilityRegionKind.SHIP_SCAN,
        VisibilityRegionKind.POTENTIAL_SENSOR_SWEEP,
        VisibilityRegionKind.POTENTIAL_MINEFIELD_DETECT,
        VisibilityRegionKind.ACTIVE_SENSOR_SWEEP,
        VisibilityRegionKind.WORMHOLE_SCAN,
        VisibilityRegionKind.ACTIVE_MINEFIELD_DETECT,
    ]


def test_kind_without_origins_has_empty_coverage_and_no_overlay(sample_turn):
    turn = replace(sample_turn, ships=[])
    turn_coverage = build_turn_coverage(turn, turn.settings.turn)
    assert turn_coverage.turn == sample_turn.settings.turn
    assert set(turn_coverage.coverages) == set(VisibilityRegionKind)
    assert turn_coverage.coverages[VisibilityRegionKind.ACTIVE_SENSOR_SWEEP].disks == ()
    assert [
        overlay.kind for overlay in build_visibility_overlays(SINGLE_TURN_COVERAGE, turn_coverage)
    ] == [VisibilityRegionKind.SHIP_SCAN]


@pytest.mark.parametrize("case", _RECORDED_REGION_OVERLAYS, ids=lambda case: case["name"])
def test_overlays_from_saved_coverage_match_recording(case: dict):
    turn = turn_info_from_json(json.loads((ASSETS_DIR / case["turnAsset"]).read_text()))
    turn = replace(
        turn,
        ships=[
            replace(ship, mission=case["shipMissions"].get(str(ship.id), ship.mission))
            for ship in turn.ships
        ],
    )
    if case["nebulas"] is not None:
        turn = replace(
            turn,
            nebulas=[
                Nebula(id=nebula_id, x=x, y=y, radius=radius, intensity=intensity)
                for nebula_id, x, y, radius, intensity in case["nebulas"]
            ],
        )

    saved = json.loads(
        json.dumps(turn_coverage_to_json(build_turn_coverage(turn, turn.settings.turn)))
    )
    overlays = build_visibility_overlays(
        SINGLE_TURN_COVERAGE, turn_coverage_from_json(SINGLE_TURN_COVERAGE, saved)
    )
    assert [
        map_region_overlay_to_wire(overlay)
        for overlay in overlays
        if overlay.kind != VisibilityRegionKind.WORMHOLE_SCAN
    ] == case["regionOverlays"]


def test_visibility_includes_partner_ship_as_origin(sample_turn):
    partner_id = 4
    relations = [
        Relation(
            id=1,
            playerid=sample_turn.player.id,
            playertoid=partner_id,
            relationto=3,
            relationfrom=3,
            conflictlevel=0,
            color="",
        )
    ]
    turn = replace(sample_turn, relations=relations)
    owners = visibility_owner_ids(turn.player.id, turn.relations)
    assert partner_id in owners
    origins = ship_scan_origins(
        turn.planets,
        turn.ships,
        turn.hulls,
        owners,
        ship_scan_range=float(turn.settings.shipscanrange),
    )
    partner_ships = [s for s in turn.ships if s.ownerid == partner_id]
    assert partner_ships
    assert any(o.x == partner_ships[0].x and o.y == partner_ships[0].y for o in origins)
