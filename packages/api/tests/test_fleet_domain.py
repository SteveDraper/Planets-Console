"""Tests for fleet analytic domain types and JSON codecs."""

from __future__ import annotations

import pytest
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.serialization import (
    append_fleet_evidence_event,
    fleet_acquisition_ledger_from_json,
    fleet_acquisition_ledger_to_json,
    fleet_build_option_set_from_json,
    fleet_build_option_set_to_json,
    fleet_count_discrepancy_from_json,
    fleet_count_discrepancy_to_json,
    fleet_evidence_event_to_json,
    fleet_field_constraint_from_json,
    fleet_field_constraint_to_json,
    fleet_materialization_provenance_from_json,
    fleet_materialization_provenance_to_json,
    fleet_retirement_from_json,
    fleet_retirement_to_json,
    fleet_scoreboard_departure_from_json,
    fleet_scoreboard_departure_to_json,
    fleet_ship_record_from_json,
    fleet_ship_record_to_json,
    persisted_fleet_ledger_from_json,
    persisted_fleet_ledger_to_json,
)
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetAlibi,
    FleetBuildOptionSet,
    FleetCountDiscrepancy,
    FleetEvidenceEvent,
    FleetFieldBounded,
    FleetFieldKnown,
    FleetFieldOptions,
    FleetFieldRegion,
    FleetFieldRegionStarbaseCoord,
    FleetFieldUnknown,
    FleetLastSeen,
    FleetMaterializationProvenance,
    FleetPossiblyLost,
    FleetRetiredLost,
    FleetRetiredTraded,
    FleetRetirement,
    FleetRowQualifiers,
    FleetScoreboardDeparture,
    FleetShipRecord,
    FleetShipRecordFields,
    PersistedFleetLedger,
)
from api.errors import ValidationError


@pytest.mark.parametrize(
    ("constraint", "wire"),
    [
        (FleetFieldKnown(value=318), {"kind": "known", "value": 318}),
        (FleetFieldUnknown(), {"kind": "unknown"}),
        (
            FleetFieldBounded(operator="lte", value=318),
            {"kind": "bounded", "operator": "lte", "value": 318},
        ),
        (
            FleetFieldOptions(values=(9, 13)),
            {"kind": "options", "values": [9, 13]},
        ),
        (
            FleetFieldRegion(
                planet_ids=(101, 202),
                starbase_coords=(FleetFieldRegionStarbaseCoord(x=1000, y=2000),),
                overlay_id="sb-region-1",
            ),
            {
                "kind": "region",
                "planetIds": [101, 202],
                "starbaseCoords": [{"x": 1000, "y": 2000}],
                "overlayId": "sb-region-1",
            },
        ),
    ],
)
def test_fleet_field_constraint_round_trip(constraint, wire):
    assert fleet_field_constraint_to_json(constraint) == wire
    restored = fleet_field_constraint_from_json(wire)
    assert restored == constraint
    assert fleet_field_constraint_to_json(restored) == wire


def test_fleet_build_option_set_round_trip():
    option_set = FleetBuildOptionSet(
        combo_id="combo_13_9_3_6_8_6",
        label="Heavy Cruiser / Transwarp",
        solution_rank_weight=42,
        hull_id=13,
        engine_id=9,
        beam_id=3,
        torp_id=6,
        beam_count=8,
        launcher_count=6,
    )
    wire = fleet_build_option_set_to_json(option_set)
    restored = fleet_build_option_set_from_json(wire)
    assert restored == option_set
    assert fleet_build_option_set_to_json(restored) == wire


def test_fleet_build_option_set_round_trip_unknown_military_sentinel_and_envelope():
    option_set = FleetBuildOptionSet(
        combo_id="unknown_military_ship",
        label="Unknown military ship",
        hull_id=-1,
        military_score_delta_2x_min=232,
        military_score_delta_2x_max=2180,
    )
    wire = fleet_build_option_set_to_json(option_set)
    assert wire["hullId"] == -1
    assert wire["militaryScoreDelta2xMin"] == 232
    assert wire["militaryScoreDelta2xMax"] == 2180
    restored = fleet_build_option_set_from_json(wire)
    assert restored == option_set
    assert fleet_build_option_set_to_json(restored) == wire


def test_fleet_build_option_set_round_trip_unknown_counts():
    option_set = FleetBuildOptionSet(
        hull_id=13,
        label="Fog hull only",
        beam_count=None,
        launcher_count=None,
    )
    wire = fleet_build_option_set_to_json(option_set)
    assert wire["beamCount"] is None
    assert wire["launcherCount"] is None
    restored = fleet_build_option_set_from_json(wire)
    assert restored == option_set
    assert fleet_build_option_set_to_json(restored) == wire


def test_fleet_ship_record_round_trip_with_qualifiers_and_fields():
    record = FleetShipRecord(
        record_id="rec-1",
        disposition="active",
        qualifiers=FleetRowQualifiers(
            possibly_lost=FleetPossiblyLost(since_turn=7, source="scoreboard"),
            alibi=FleetAlibi(after_turn=7, sighting_turn=9, source="turnInfo.ships"),
        ),
        fields=FleetShipRecordFields(
            ship_id=FleetFieldBounded(operator="lte", value=318),
            hull=FleetFieldKnown(value=13),
            engine=FleetFieldKnown(value=9),
            beams=FleetFieldOptions(values=(3, 5)),
            launchers=FleetFieldUnknown(),
            built_turn=FleetFieldKnown(value=4),
            location=FleetFieldRegion(planet_ids=(55,)),
        ),
        build_option_sets=[
            FleetBuildOptionSet(
                combo_id="combo_a",
                label="Option A",
                solution_rank_weight=10,
                hull_id=13,
                engine_id=9,
            ),
            FleetBuildOptionSet(
                combo_id="combo_b",
                label="Option B",
                solution_rank_weight=5,
                hull_id=1,
                engine_id=2,
            ),
        ],
        display_default_option_set_index=0,
        last_seen=FleetLastSeen(turn=9, x=1200, y=800, planet_id=55),
        events=[
            FleetEvidenceEvent(
                event_id="evt-1",
                kind="sighting",
                turn=9,
                source="turnInfo.ships",
                payload={"shipId": 301},
            )
        ],
    )

    wire = fleet_ship_record_to_json(record)
    restored = fleet_ship_record_from_json(wire)
    assert restored == record
    assert fleet_ship_record_to_json(restored) == wire


def test_append_fleet_evidence_event_appends_and_round_trips():
    record = FleetShipRecord(record_id="rec-2")
    first = FleetEvidenceEvent(
        event_id="evt-1",
        kind="scoreboard_delta",
        turn=3,
        source="scoreboard",
        payload={"warshipDelta": 1},
    )
    second = FleetEvidenceEvent(
        event_id="evt-2",
        kind="inference_update",
        turn=3,
        source="scores",
        payload={"solutionRankWeight": 12},
    )

    append_fleet_evidence_event(record, first)
    append_fleet_evidence_event(record, second)

    assert record.events == [first, second]

    wire = fleet_ship_record_to_json(record)
    restored = fleet_ship_record_from_json(wire)
    assert restored.events == [first, second]
    assert fleet_evidence_event_to_json(restored.events[1]) == fleet_evidence_event_to_json(second)


def test_fleet_count_discrepancy_round_trip():
    discrepancy = FleetCountDiscrepancy(
        host_turn=8,
        active_row_count=5,
        scoreboard_implied_count=4,
        report_refs=("report:host:8:player:2",),
    )
    wire = fleet_count_discrepancy_to_json(discrepancy)
    restored = fleet_count_discrepancy_from_json(wire)
    assert restored == discrepancy
    assert fleet_count_discrepancy_to_json(restored) == wire


def test_fleet_materialization_provenance_round_trip():
    provenance = FleetMaterializationProvenance(
        turn_evidence_at_n=True,
        prior_ledger_at_n_minus_1=False,
    )
    wire = fleet_materialization_provenance_to_json(provenance)
    restored = fleet_materialization_provenance_from_json(wire)
    assert restored == provenance
    assert restored.is_final is False


def test_persisted_fleet_ledger_round_trip():
    persisted = PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=8, player_name="koshling"),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
        materialization_version=FLEET_MATERIALIZATION_VERSION,
    )
    wire = persisted_fleet_ledger_to_json(persisted)
    restored = persisted_fleet_ledger_from_json(wire)
    assert restored == persisted


def test_fleet_acquisition_ledger_round_trip():
    ledger = FleetAcquisitionLedger(
        player_id=3,
        player_name="player-3",
        records=[FleetShipRecord(record_id="rec-3")],
    )
    wire = fleet_acquisition_ledger_to_json(ledger)
    restored = fleet_acquisition_ledger_from_json(wire)
    assert restored == ledger
    assert fleet_acquisition_ledger_to_json(restored) == wire


def test_fleet_field_constraint_region_requires_locator():
    with pytest.raises(ValidationError, match="requires at least one locator"):
        fleet_field_constraint_from_json({"kind": "region"})


@pytest.mark.parametrize(
    ("from_json", "wire", "match"),
    [
        (
            fleet_field_constraint_from_json,
            {"kind": "bounded", "operator": "neq", "value": 1},
            "bounded operator is invalid",
        ),
        (
            fleet_field_constraint_from_json,
            {"kind": "options", "values": []},
            "requires non-empty values",
        ),
        (
            fleet_field_constraint_from_json,
            {"kind": "bogus"},
            "unknown fleet field constraint kind",
        ),
        (
            fleet_ship_record_from_json,
            {
                "recordId": "rec-1",
                "disposition": "active",
                "fields": {
                    "shipId": {"kind": "unknown"},
                    "hull": {"kind": "unknown"},
                    "engine": {"kind": "unknown"},
                    "beams": {"kind": "unknown"},
                    "launchers": {"kind": "unknown"},
                    "builtTurn": {"kind": "unknown"},
                    "location": {"kind": "unknown"},
                },
                "events": ["not-an-object"],
            },
            "fleet ship record events\\[0\\] must be an object",
        ),
        (
            fleet_ship_record_from_json,
            {
                "recordId": "rec-1",
                "disposition": "vanished",
                "fields": {
                    "shipId": {"kind": "unknown"},
                    "hull": {"kind": "unknown"},
                    "engine": {"kind": "unknown"},
                    "beams": {"kind": "unknown"},
                    "launchers": {"kind": "unknown"},
                    "builtTurn": {"kind": "unknown"},
                    "location": {"kind": "unknown"},
                },
            },
            "disposition is invalid",
        ),
        (
            fleet_ship_record_from_json,
            {
                "recordId": "rec-1",
                "disposition": "active",
                "fields": {
                    "shipId": {"kind": "unknown"},
                    "hull": {"kind": "unknown"},
                    "engine": {"kind": "unknown"},
                    "beams": {"kind": "unknown"},
                    "launchers": {"kind": "unknown"},
                    "builtTurn": {"kind": "unknown"},
                    "location": {"kind": "unknown"},
                },
                "buildOptionSets": [],
                "displayDefaultOptionSetIndex": 0,
            },
            "displayDefaultOptionSetIndex requires buildOptionSets",
        ),
        (
            fleet_acquisition_ledger_from_json,
            {"playerId": 1, "records": [42]},
            "fleet acquisition ledger records\\[0\\] must be an object",
        ),
    ],
)
def test_fleet_deserialization_rejects_invalid_wire(from_json, wire, match):
    with pytest.raises(ValidationError, match=match):
        from_json(wire)


def test_fleet_evidence_event_rejects_invalid_kind():
    with pytest.raises(ValidationError, match="kind is invalid"):
        fleet_ship_record_from_json(
            {
                "recordId": "rec-1",
                "disposition": "active",
                "fields": {
                    "shipId": {"kind": "unknown"},
                    "hull": {"kind": "unknown"},
                    "engine": {"kind": "unknown"},
                    "beams": {"kind": "unknown"},
                    "launchers": {"kind": "unknown"},
                    "builtTurn": {"kind": "unknown"},
                    "location": {"kind": "unknown"},
                },
                "events": [
                    {
                        "eventId": "evt-1",
                        "kind": "sightng",
                        "turn": 1,
                        "source": "turnInfo.ships",
                    }
                ],
            }
        )


def test_fleet_ship_record_merged_disposition_round_trip():
    record = FleetShipRecord(
        record_id="rec-merged",
        disposition="merged",
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(value=101),
            hull=FleetFieldKnown(value=13),
        ),
    )
    wire = fleet_ship_record_to_json(record)
    restored = fleet_ship_record_from_json(wire)
    assert restored == record
    assert fleet_ship_record_to_json(restored) == wire


def test_fleet_count_collapse_event_round_trip():
    payload = {
        "peerRecordId": "absorbed-or-survivor-id",
        "shipId": 101,
        "shipClass": "warship",
        "constraintTightness": "bounded_lte",
        "tieBreak": "ship_id",
        "candidateSetSize": 4,
        "remainingSurplus": 3,
    }
    event = FleetEvidenceEvent(
        event_id="evt-collapse",
        kind="count_collapse",
        turn=9,
        source="fleet.count_collapse",
        payload=payload,
    )
    record = FleetShipRecord(
        record_id="rec-collapse",
        events=[event],
    )
    wire = fleet_ship_record_to_json(record)
    restored = fleet_ship_record_from_json(wire)
    assert restored.events == [event]
    assert fleet_evidence_event_to_json(restored.events[0]) == fleet_evidence_event_to_json(event)


def test_fleet_field_constraint_region_round_trip_overlay_only():
    constraint = FleetFieldRegion(overlay_id="sb-region-2")
    wire = fleet_field_constraint_to_json(constraint)
    assert wire == {"kind": "region", "overlayId": "sb-region-2"}
    restored = fleet_field_constraint_from_json(wire)
    assert restored == constraint


def test_fleet_scoreboard_departure_round_trip_and_drops():
    departure = FleetScoreboardDeparture(scoreboard_turn=12, warships=2, freighters=0)
    wire = fleet_scoreboard_departure_to_json(departure)
    assert wire == {"scoreboardTurn": 12, "warships": 2, "freighters": 0}
    assert fleet_scoreboard_departure_from_json(wire) == departure
    assert departure.drops("warship") == 2
    assert departure.drops("freighter") == 0


@pytest.mark.parametrize(
    ("retirement", "wire"),
    [
        (
            FleetRetirement(
                outcome=FleetRetiredLost(),
                turn=12,
                source="scores.inference",
                ship_class="warship",
                charged_departure_turn=12,
            ),
            {
                "kind": "lost",
                "turn": 12,
                "source": "scores.inference",
                "shipClass": "warship",
                "chargedDepartureTurn": 12,
            },
        ),
        (
            FleetRetirement(
                outcome=FleetRetiredTraded(counterparty_player_id=4),
                turn=9,
                source="scores.inference",
                ship_class="freighter",
                charged_departure_turn=None,
            ),
            {
                "kind": "traded",
                "counterpartyPlayerId": 4,
                "turn": 9,
                "source": "scores.inference",
                "shipClass": "freighter",
                "chargedDepartureTurn": None,
            },
        ),
    ],
)
def test_fleet_retirement_round_trip(retirement, wire):
    assert fleet_retirement_to_json(retirement) == wire
    assert fleet_retirement_from_json(wire) == retirement


def test_fleet_ship_record_round_trips_retirement():
    record = FleetShipRecord(
        record_id="rec-lost",
        disposition="lost",
        retirement=FleetRetirement(
            outcome=FleetRetiredLost(),
            turn=12,
            source="scores.inference",
            ship_class="warship",
            charged_departure_turn=12,
        ),
    )
    wire = fleet_ship_record_to_json(record)
    assert wire["retirement"]["kind"] == "lost"
    restored = fleet_ship_record_from_json(wire)
    assert restored == record
    assert fleet_ship_record_to_json(restored) == wire


def test_fleet_ship_record_without_retirement_omits_it():
    wire = fleet_ship_record_to_json(FleetShipRecord(record_id="rec-active"))
    assert "retirement" not in wire
    assert fleet_ship_record_from_json(wire).retirement is None


def test_fleet_acquisition_ledger_round_trips_scoreboard_departures():
    ledger = FleetAcquisitionLedger(
        player_id=3,
        scoreboard_departures=[
            FleetScoreboardDeparture(scoreboard_turn=7, warships=1, freighters=0),
            FleetScoreboardDeparture(scoreboard_turn=9, warships=0, freighters=2),
        ],
    )
    wire = fleet_acquisition_ledger_to_json(ledger)
    assert wire["scoreboardDepartures"] == [
        {"scoreboardTurn": 7, "warships": 1, "freighters": 0},
        {"scoreboardTurn": 9, "warships": 0, "freighters": 2},
    ]
    assert fleet_acquisition_ledger_from_json(wire) == ledger


def test_fleet_acquisition_ledger_always_writes_scoreboard_departures():
    wire = fleet_acquisition_ledger_to_json(FleetAcquisitionLedger(player_id=3))
    assert wire["scoreboardDepartures"] == []


def test_persisted_ledger_body_without_departures_or_retirement_decodes():
    body = {
        "ledger": {
            "playerId": 5,
            "playerName": "p5",
            "records": [
                {
                    "recordId": "rec-pinned",
                    "disposition": "lost",
                    "fields": fleet_ship_record_to_json(FleetShipRecord(record_id="x"))["fields"],
                }
            ],
        },
        "provenance": {},
        "materializationVersion": 12,
    }
    persisted = persisted_fleet_ledger_from_json(body)
    assert persisted.ledger.scoreboard_departures == []
    assert persisted.ledger.records[0].disposition == "lost"
    assert persisted.ledger.records[0].retirement is None
    assert persisted.materialization_version == 12


_RETIREMENT_WIRE = {
    "kind": "lost",
    "turn": 12,
    "source": "scores.inference",
    "shipClass": "warship",
    "chargedDepartureTurn": 12,
}


@pytest.mark.parametrize(
    ("from_json", "wire", "match"),
    [
        (
            fleet_scoreboard_departure_from_json,
            {"scoreboardTurn": 7, "warships": 0, "freighters": 0},
            "at least one drop",
        ),
        (
            fleet_scoreboard_departure_from_json,
            {"scoreboardTurn": 7, "warships": -1, "freighters": 2},
            "must be non-negative",
        ),
        (
            fleet_scoreboard_departure_from_json,
            {"scoreboardTurn": "7", "warships": 1, "freighters": 0},
            "scoreboardTurn must be an int",
        ),
        (
            fleet_scoreboard_departure_from_json,
            {"scoreboardTurn": 7, "warships": True, "freighters": 0},
            "warships must be an int",
        ),
        (
            fleet_acquisition_ledger_from_json,
            {"playerId": 1, "scoreboardDepartures": {}},
            "scoreboardDepartures must be a list",
        ),
        (
            fleet_retirement_from_json,
            {**_RETIREMENT_WIRE, "source": "fleet.mystery"},
            "source is invalid",
        ),
        (
            fleet_retirement_from_json,
            {**_RETIREMENT_WIRE, "shipClass": "starbase"},
            "shipClass is invalid",
        ),
        (
            fleet_retirement_from_json,
            {**_RETIREMENT_WIRE, "kind": "unknown"},
            "unknown fleet retirement kind",
        ),
        (
            fleet_retirement_from_json,
            {**_RETIREMENT_WIRE, "kind": "traded"},
            "counterpartyPlayerId must be an int",
        ),
        (
            fleet_retirement_from_json,
            {**_RETIREMENT_WIRE, "counterpartyPlayerId": 4},
            "lost must not carry counterpartyPlayerId",
        ),
        (
            fleet_retirement_from_json,
            {**_RETIREMENT_WIRE, "chargedDepartureTurn": "12"},
            "chargedDepartureTurn must be an int",
        ),
        (
            fleet_retirement_from_json,
            {key: value for key, value in _RETIREMENT_WIRE.items() if key != "turn"},
            "turn must be an int",
        ),
        (
            fleet_ship_record_from_json,
            {
                **fleet_ship_record_to_json(FleetShipRecord(record_id="rec-1")),
                "retirement": "lost",
            },
            "retirement must be an object",
        ),
    ],
)
def test_fleet_retirement_and_departure_decode_rejects_malformed_wire(from_json, wire, match):
    with pytest.raises(ValidationError, match=match):
        from_json(wire)
