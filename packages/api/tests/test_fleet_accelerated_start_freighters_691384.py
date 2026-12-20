"""Game 691384's Evil Empire ships keep their identities on turn 12.

Entering turn 12 the Evil Empire (player 8) holds five freighter rows: its starting
freighter, ship 8, the accelerated window's and the reported host turn's freighter
placeholders, and the turn 5 and turn 10 builds. On turn 12 ship 8 is owned by
player 3, and the perspective sees Evil Empire freighters 30, 44 and 80.

Its warships are the turn 4 probe, ship 15, and unsighted builds of turns 6, 7, 8,
9 and 11. On turn 12 the perspective sees Evil Empire warships 4 (an Aggregator
Class Interdictor), 23, 52, 59 and 65. Id 4 is player 4's starting freighter, held
through turn 10, so only the turn 11 build can be ship 4.
"""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest
from api.analytics.fleet.observation_ingest import apply_id_bounds_then_observations
from api.analytics.fleet.scoreboard_counts import accelerated_start_ship_id_bound
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetBuildOptionSet,
    FleetEvidenceEvent,
    FleetFieldBounded,
    FleetFieldKnown,
    FleetLastSeen,
    FleetRetiredTraded,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.analytics.military_score_inference.ship_build_combos import (
    GENERIC_FREIGHTER_COMBO_ID,
    GENERIC_ZERO_MILITARY_SCORE_LABEL,
)
from api.concepts.accelerated_scoreboard import HOMEBASE_STARTING_FREIGHTER_HULL_ID
from api.concepts.hulls import GENERIC_FREIGHTER_SENTINEL_HULL_ID
from api.concepts.ship_id_holds import OpeningStarterEvidence
from api.models.game import TurnInfo

from tests import scoreboard_691384_fixtures as game_691384
from tests.fleet_fixtures import fleet_turn_context, unobserved_placeholder
from tests.ship_id_holds_fixtures import censuses_691384, slot_starter_evidence

PLAYER_ID = game_691384.FREIGHTER_HANDOVER_PLAYER_ID
STARTING_FREIGHTER_SHIP_ID = 8
# The id bounds the turn 5 and turn 10 scoreboards gave their freighter builds.
TURN_5_FREIGHTER_ID_BOUND = 46
TURN_10_FREIGHTER_ID_BOUND = 88
SIGHTED_FREIGHTER_IDS = (30, 44, 80)
PLACEHOLDER_RECORD_IDS = ("accelerated-window", "reported-host-turn", "turn-5", "turn-10")


def _starting_freighter() -> FleetShipRecord:
    """Ship 8, matched to the homeworld's starting freighter on turn 11."""
    return FleetShipRecord(
        record_id="starting-freighter",
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(STARTING_FREIGHTER_SHIP_ID),
            hull=FleetFieldKnown(HOMEBASE_STARTING_FREIGHTER_HULL_ID),
            built_turn=FleetFieldKnown(1),
        ),
        build_option_sets=[FleetBuildOptionSet(hull_id=HOMEBASE_STARTING_FREIGHTER_HULL_ID)],
        last_seen=FleetLastSeen(turn=game_691384.FREIGHTER_HANDOVER_TURN - 1, x=2182, y=2339),
        events=[
            FleetEvidenceEvent(
                event_id=str(uuid.uuid4()),
                kind="scoreboard_delta",
                turn=game_691384.PRIOR_TURN,
                source="scoreboard",
                payload={
                    "shipClass": "freighter",
                    "warshipDelta": 0,
                    "freighterDelta": 0,
                    "homeworldStartingInventory": True,
                },
            )
        ],
    )


def _freighter_placeholder(
    record_id: str,
    *,
    scoreboard_turn: int,
    built_turn: int,
    max_ship_id: int,
) -> FleetShipRecord:
    """An unsighted freighter build whose inference solved to the generic freighter."""
    record = unobserved_placeholder(record_id, "freighter", built_scoreboard_turn=scoreboard_turn)
    record.fields = FleetShipRecordFields(
        ship_id=FleetFieldBounded(operator="lte", value=max_ship_id),
        built_turn=FleetFieldKnown(built_turn),
    )
    record.build_option_sets = [
        FleetBuildOptionSet(
            combo_id=GENERIC_FREIGHTER_COMBO_ID,
            label=GENERIC_ZERO_MILITARY_SCORE_LABEL,
            hull_id=GENERIC_FREIGHTER_SENTINEL_HULL_ID,
            beam_count=0,
            launcher_count=0,
        )
    ]
    return record


def _ledger_entering_turn_12() -> FleetAcquisitionLedger:
    accelerated_bound = accelerated_start_ship_id_bound(
        game_691384.raw_turn_691384(game_691384.PRIOR_TURN)
    )
    assert accelerated_bound is not None
    window_scoreboard_turn = game_691384.PRIOR_TURN - 1
    return FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        records=[
            _starting_freighter(),
            _freighter_placeholder(
                "accelerated-window",
                scoreboard_turn=window_scoreboard_turn,
                built_turn=window_scoreboard_turn,
                max_ship_id=accelerated_bound,
            ),
            _freighter_placeholder(
                "reported-host-turn",
                scoreboard_turn=game_691384.PRIOR_TURN,
                built_turn=game_691384.PRIOR_TURN,
                max_ship_id=accelerated_bound,
            ),
            _freighter_placeholder(
                "turn-5", scoreboard_turn=5, built_turn=5, max_ship_id=TURN_5_FREIGHTER_ID_BOUND
            ),
            _freighter_placeholder(
                "turn-10", scoreboard_turn=10, built_turn=10, max_ship_id=TURN_10_FREIGHTER_ID_BOUND
            ),
        ],
    )


def _ingested_turn_12_ledger() -> FleetAcquisitionLedger:
    ledger = _ledger_entering_turn_12()
    turn = game_691384.raw_turn_691384(game_691384.FREIGHTER_HANDOVER_TURN)
    apply_id_bounds_then_observations(
        ledger, fleet_turn_context(turn), perspective=game_691384.PERSPECTIVE
    )
    return ledger


def _record(ledger: FleetAcquisitionLedger, record_id: str) -> FleetShipRecord:
    return next(record for record in ledger.records if record.record_id == record_id)


def test_every_sighted_freighter_matches_an_inferred_build():
    ledger = _ingested_turn_12_ledger()

    matched = {
        record.fields.ship_id.value: record.record_id
        for record in ledger.records
        if record.record_id in PLACEHOLDER_RECORD_IDS
        and isinstance(record.fields.ship_id, FleetFieldKnown)
    }
    assert set(matched) == set(SIGHTED_FREIGHTER_IDS)
    assert any(event.kind == "option_set_match" for event in _record(ledger, matched[80]).events)


def test_the_handed_over_starting_freighter_retires_traded_without_absorbing_a_placeholder():
    ledger = _ingested_turn_12_ledger()

    starting_freighter = _record(ledger, "starting-freighter")
    assert starting_freighter.retirement is not None
    assert starting_freighter.retirement.outcome == FleetRetiredTraded(
        counterparty_player_id=game_691384.FREIGHTER_HANDOVER_RECIPIENT_ID
    )
    collapses = [
        event
        for record in ledger.records
        for event in record.events
        if event.kind == "count_collapse"
    ]
    assert not any(event.payload.get("shipId") == STARTING_FREIGHTER_SHIP_ID for event in collapses)
    assert all(
        _record(ledger, record_id).disposition == "active" for record_id in PLACEHOLDER_RECORD_IDS
    )


AGGREGATOR_HULL_ID = 123
AGGREGATOR_SHIP_ID = 4
PROBE_SHIP_ID = 15
# Warship hulls the turn-12 sightings and the probe show; the trimmed turn keeps only
# its freighter hulls.
WARSHIP_HULLS = {
    68: "Moscow Class Star Escort",
    69: "Super Star Destroyer",
    75: "Super Star Frigate",
    77: "Pl21 Probe",
    AGGREGATOR_HULL_ID: "Aggregator Class Interdictor",
    2076: "Super Star Carrier+",
}
TRANSWARP_DRIVE_ID = 9
PLASMA_BOLT_ID = 3


def _fit(
    hull_id: int, engine_id: int, beam_id: int, beam_count: int, weight: int
) -> FleetBuildOptionSet:
    return FleetBuildOptionSet(
        hull_id=hull_id,
        engine_id=engine_id,
        beam_id=beam_id,
        beam_count=beam_count,
        launcher_count=0,
        solution_rank_weight=weight,
    )


# Each unsighted warship build's fits that a turn-12 sighting's hull admits. The
# turn 6 build's Aggregator fit outranks the turn 11 one, so without the hold rule
# ship 4 would take the turn 6 build.
WARSHIP_BUILD_FITS = {
    6: [_fit(68, 9, 3, 4, -537), _fit(AGGREGATOR_HULL_ID, 1, 2, 6, -500)],
    7: [_fit(75, 9, 6, 5, -249), _fit(AGGREGATOR_HULL_ID, 5, 6, 6, -510)],
    8: [_fit(75, 9, 2, 5, -300), _fit(2076, 4, 8, 5, -600)],
    9: [_fit(2076, 9, 6, 6, -538)],
    11: [_fit(75, 9, 9, 5, -560), _fit(AGGREGATOR_HULL_ID, 9, 3, 6, -556)],
}
WARSHIP_BUILD_ID_BOUNDS = {6: 54, 7: 63, 8: 72, 9: 80, 11: 95}


def _turn_12_with_warship_hulls() -> TurnInfo:
    turn = game_691384.raw_turn_691384(game_691384.FREIGHTER_HANDOVER_TURN)
    template = turn.hulls[0]
    warship_hulls = [
        replace(template, id=hull_id, name=name, beams=4) for hull_id, name in WARSHIP_HULLS.items()
    ]
    return replace(turn, hulls=[*turn.hulls, *warship_hulls])


def _warship_build(built_turn: int) -> FleetShipRecord:
    record = unobserved_placeholder(
        f"turn-{built_turn}", "warship", built_scoreboard_turn=built_turn
    )
    record.fields = FleetShipRecordFields(
        ship_id=FleetFieldBounded(operator="lte", value=WARSHIP_BUILD_ID_BOUNDS[built_turn]),
        built_turn=FleetFieldKnown(built_turn),
    )
    record.build_option_sets = list(WARSHIP_BUILD_FITS[built_turn])
    return record


def _probe() -> FleetShipRecord:
    """Ship 15, the turn 4 probe, last seen on turn 10."""
    return FleetShipRecord(
        record_id="probe",
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(PROBE_SHIP_ID),
            hull=FleetFieldKnown(77),
            built_turn=FleetFieldKnown(4),
        ),
        last_seen=FleetLastSeen(turn=10, x=2200, y=2300),
        events=[
            FleetEvidenceEvent(
                event_id=str(uuid.uuid4()),
                kind="position_update",
                turn=10,
                source="turnInfo.ships",
                payload={"shipId": PROBE_SHIP_ID},
            )
        ],
    )


def _ingested_turn_12_warships(
    opening_starter_evidence: OpeningStarterEvidence | None,
) -> FleetAcquisitionLedger:
    ledger = FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        records=[_probe(), *(_warship_build(built_turn) for built_turn in WARSHIP_BUILD_FITS)],
    )
    turn = _turn_12_with_warship_hulls()
    context = fleet_turn_context(
        turn, censuses=censuses_691384(), opening_starter_evidence=opening_starter_evidence
    )
    apply_id_bounds_then_observations(ledger, context, perspective=game_691384.PERSPECTIVE)
    return ledger


def _slot_starter_evidence() -> OpeningStarterEvidence:
    """Turn 1 showing the viewpoint's starter on its slot id: the owner-known level's gate."""
    return slot_starter_evidence(
        game_691384.raw_turn_691384(game_691384.FREIGHTER_HANDOVER_TURN), game_691384.PERSPECTIVE
    )


@pytest.mark.parametrize(
    "opening_starter_evidence",
    [None, _slot_starter_evidence()],
    ids=["order-free level", "both levels"],
)
def test_ship_4_takes_the_turn_11_aggregator_build(
    opening_starter_evidence: OpeningStarterEvidence | None,
):
    """The order-free level alone holds id 4 through turn 7, ruling out the turn 6 and 7 builds."""
    ledger = _ingested_turn_12_warships(opening_starter_evidence)

    ship_4 = _record(ledger, "turn-11")
    assert ship_4.fields.ship_id == FleetFieldKnown(AGGREGATOR_SHIP_ID)
    assert ship_4.fields.hull == FleetFieldKnown(AGGREGATOR_HULL_ID)
    shown = ship_4.build_option_sets[ship_4.display_default_option_set_index]
    assert (shown.engine_id, shown.beam_id) == (TRANSWARP_DRIVE_ID, PLASMA_BOLT_ID)
    match = next(event for event in ship_4.events if event.kind == "option_set_match")
    assert match.payload["excludedByIdHold"] == 2
    assert match.payload["candidateSetSize"] == 1
    for built_turn in (6, 7):
        assert _record(ledger, f"turn-{built_turn}").fields.ship_id != FleetFieldKnown(
            AGGREGATOR_SHIP_ID
        )


def test_the_owner_known_level_keeps_the_turn_8_build_out_of_ship_4():
    """Player 4's own starter hold runs through turn 10, past the turn 8 build."""
    both_levels = _record(_ingested_turn_12_warships(_slot_starter_evidence()), "turn-8")
    order_free_only = _record(_ingested_turn_12_warships(None), "turn-8")

    assert both_levels.disposition == "merged"
    assert both_levels.fields.ship_id == FleetFieldKnown(PROBE_SHIP_ID)
    assert order_free_only.disposition == "merged"
    assert order_free_only.fields.ship_id == FleetFieldKnown(AGGREGATOR_SHIP_ID)
