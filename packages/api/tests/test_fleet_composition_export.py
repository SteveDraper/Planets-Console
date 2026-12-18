"""Unit tests for fleet composition export materialization."""

from __future__ import annotations

from api.analytics.export_types import ExportScope
from api.analytics.fleet.composition_export import build_fleet_composition_branch
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetBuildOptionSet,
    FleetFieldKnown,
    FleetFieldUnknown,
    FleetShipRecord,
    FleetShipRecordFields,
    FleetTurnSnapshot,
)

from tests.fleet_fixtures import retire_ledger_record, single_ship_turn


def _composition_for_records(records, *, turn, player_id=8, lost_record_ids=()):
    ledger = FleetAcquisitionLedger(player_id=player_id, records=records)
    for record_id in lost_record_ids:
        retire_ledger_record(ledger, record_id, turn=turn.settings.turn)
    snapshot = FleetTurnSnapshot(players=[ledger])
    scope = ExportScope(
        game_id=628580,
        perspective=1,
        turn=turn.settings.turn,
        player_id=player_id,
    )
    return build_fleet_composition_branch(snapshot, scope, turn=turn)


def test_build_composition_omits_non_active_and_unknown_fields():
    turn = single_ship_turn(
        turn_number=1,
        ship_id=1,
        owner_id=8,
        x=100,
        y=100,
        hull_id=15,
        engine_id=3,
        beam_id=3,
        torpedoid=3,
    )
    composition = _composition_for_records(
        [
            FleetShipRecord(
                record_id="active",
                disposition="active",
                fields=FleetShipRecordFields(
                    hull=FleetFieldKnown(15),
                    engine=FleetFieldKnown(3),
                    beams=FleetFieldKnown(3),
                    launchers=FleetFieldKnown(3),
                ),
            ),
            FleetShipRecord(
                record_id="lost",
                fields=FleetShipRecordFields(
                    hull=FleetFieldKnown(15),
                    launchers=FleetFieldKnown(3),
                ),
            ),
            FleetShipRecord(
                record_id="placeholder",
                disposition="active",
                fields=FleetShipRecordFields(
                    hull=FleetFieldUnknown(),
                    launchers=FleetFieldUnknown(),
                ),
            ),
        ],
        turn=turn,
        lost_record_ids=("lost",),
    )
    assert composition["hullTypes"] == {"15": 1}
    assert composition["beamTypes"] == {"3": 1}
    assert composition["launcherTypes"] == {"3": 1}
    assert composition["maxTechLevel"] == {
        "hulls": 1,
        "engines": 3,
        "launchers": 3,
        "beams": 2,
    }


def test_build_composition_returns_empty_when_unscoped():
    turn = single_ship_turn(
        turn_number=1,
        ship_id=1,
        owner_id=8,
        x=100,
        y=100,
        hull_id=15,
        engine_id=3,
        beam_id=3,
        torpedoid=3,
    )
    snapshot = FleetTurnSnapshot(
        players=[
            FleetAcquisitionLedger(
                player_id=8,
                records=[
                    FleetShipRecord(
                        record_id="active",
                        disposition="active",
                        fields=FleetShipRecordFields(
                            hull=FleetFieldKnown(15),
                            engine=FleetFieldKnown(3),
                            beams=FleetFieldKnown(3),
                            launchers=FleetFieldKnown(3),
                        ),
                    ),
                ],
            ),
        ],
    )
    scope = ExportScope(
        game_id=628580,
        perspective=1,
        turn=turn.settings.turn,
        player_id=None,
    )
    composition = build_fleet_composition_branch(snapshot, scope, turn=turn)
    assert composition == {
        "hullTypes": {},
        "engineTypes": {},
        "beamTypes": {},
        "launcherTypes": {},
        "torpedoTypesLoaded": {},
        "maxTechLevel": {},
    }


def test_build_composition_skips_unknown_catalog_ids_for_max_tech_level():
    turn = single_ship_turn(
        turn_number=1,
        ship_id=1,
        owner_id=8,
        x=100,
        y=100,
        hull_id=13,
        engine_id=9,
        beam_id=3,
        torpedoid=6,
    )
    composition = _composition_for_records(
        [
            FleetShipRecord(
                record_id="active",
                disposition="active",
                fields=FleetShipRecordFields(
                    hull=FleetFieldKnown(13),
                    engine=FleetFieldKnown(9),
                    beams=FleetFieldKnown(3),
                    launchers=FleetFieldKnown(6),
                ),
            ),
        ],
        turn=turn,
    )
    assert composition["hullTypes"] == {"13": 1}
    assert composition["launcherTypes"] == {"6": 1}
    assert composition["maxTechLevel"] == {"beams": 2}


def test_build_composition_excludes_known_zero_beams_and_launchers():
    turn = single_ship_turn(
        turn_number=1,
        ship_id=1,
        owner_id=8,
        x=100,
        y=100,
        hull_id=15,
        engine_id=3,
        beam_id=3,
        torpedoid=3,
    )
    composition = _composition_for_records(
        [
            FleetShipRecord(
                record_id="no-beams-or-launchers",
                disposition="active",
                fields=FleetShipRecordFields(
                    hull=FleetFieldKnown(15),
                    engine=FleetFieldKnown(3),
                    beams=FleetFieldKnown(0),
                    launchers=FleetFieldKnown(0),
                ),
            ),
        ],
        turn=turn,
    )
    assert composition["hullTypes"] == {"15": 1}
    assert composition["beamTypes"] == {}
    assert composition["launcherTypes"] == {}


def test_build_composition_unions_build_option_sets_on_inferred_rows():
    turn = single_ship_turn(
        turn_number=1,
        ship_id=1,
        owner_id=8,
        x=100,
        y=100,
        hull_id=15,
        engine_id=3,
        beam_id=3,
        torpedoid=3,
    )
    composition = _composition_for_records(
        [
            FleetShipRecord(
                record_id="inferred-launchers",
                disposition="active",
                fields=FleetShipRecordFields(
                    launchers=FleetFieldUnknown(),
                ),
                build_option_sets=[
                    FleetBuildOptionSet(torp_id=4, label="Mk IV default"),
                    FleetBuildOptionSet(torp_id=8, label="Mk VIII alt"),
                ],
            ),
            FleetShipRecord(
                record_id="known-and-options",
                disposition="active",
                fields=FleetShipRecordFields(
                    hull=FleetFieldKnown(15),
                    engine=FleetFieldKnown(3),
                    launchers=FleetFieldKnown(6),
                ),
                build_option_sets=[
                    FleetBuildOptionSet(
                        hull_id=13,
                        engine_id=9,
                        torp_id=8,
                        label="alternate build",
                    ),
                ],
            ),
        ],
        turn=turn,
    )
    assert composition["launcherTypes"] == {"4": 1, "6": 1, "8": 2}
    assert composition["hullTypes"] == {"13": 1, "15": 1}
    assert composition["engineTypes"] == {"3": 1, "9": 1}
