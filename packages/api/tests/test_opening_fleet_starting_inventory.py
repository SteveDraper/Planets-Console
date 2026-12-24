"""Non-accelerated turn 2 seeds the starting freighter the baseline subtracts.

A built-turn-1 sighting of that hull fills the slot on the opening reveal,
including a Horwasp whose homeworld has no starbase. Re-ingesting that turn
does not duplicate the seed or its placeholders. On the accelerated
first-reliable row the same record leaves the seed in place.
"""

from dataclasses import replace

from api.analytics.fleet.chain import ensure_fleet_baseline
from api.analytics.fleet.compute_plane.turn_delta import advance_ledger_to_turn
from api.analytics.fleet.inferred_acquisition_ingest import (
    BuildPlaceholderAcquisition,
    StartingInventoryAcquisition,
    ingest_player_inferred_acquisitions,
    scoreboard_acquisition,
)
from api.analytics.fleet.types import FleetFieldKnown, FleetShipRecord, FleetShipRecordFields
from api.concepts.races import HORWASP_RACE_ID

from tests.fixtures.military_score_inference import (
    score_with_cleared_columns,
    turn_with_scoreboard,
)
from tests.fleet_fixtures import fleet_turn_context, ledger_for_player, terminal_fleet_snapshot

_STARTER_HULL_ID = 16
_STARTER_ENGINE_ID = 9
_OWNER_ID = 35


def _opening_turn(
    sample_turn,
    *,
    turn_number: int,
    freighters: int,
    capitalships: int,
    homeworld_has_starbase: bool = True,
    race_id: int | None = None,
    ships: tuple | None = None,
):
    score = score_with_cleared_columns(
        sample_turn.scores[0],
        ownerid=_OWNER_ID,
        turn=turn_number,
        militaryscore=2110 if homeworld_has_starbase else 0,
        militarychange=2110 if homeworld_has_starbase else 0,
        capitalships=capitalships,
        shipchange=capitalships,
        freighters=freighters,
        freighterchange=freighters,
        starbases=1 if homeworld_has_starbase else 0,
        starbasechange=1 if homeworld_has_starbase else 0,
        planets=1,
        planetchange=1,
    )
    turn = turn_with_scoreboard(
        sample_turn,
        turn_number=turn_number,
        acceleratedturns=0,
        scores=(score,),
        homeworld_has_starbase=homeworld_has_starbase,
        ships=ships,
    )
    if race_id is not None:
        turn = replace(
            turn,
            players=tuple(
                replace(player, raceid=race_id) if player.id == _OWNER_ID else player
                for player in turn.players
            ),
        )
    return turn


def _starter_ship(sample_turn):
    return replace(
        sample_turn.ships[0],
        id=1,
        ownerid=_OWNER_ID,
        hullid=_STARTER_HULL_ID,
        engineid=_STARTER_ENGINE_ID,
        turn=1,
        beams=0,
        bays=0,
        torps=0,
        beamid=0,
        torpedoid=0,
    )


def _active(ledger):
    return [record for record in ledger.records if record.disposition == "active"]


def _is_starting_freighter(record, *, shell_turn: int) -> bool:
    return scoreboard_acquisition(record, shell_turn) == StartingInventoryAcquisition("freighter")


def _is_turn_freighter_placeholder(record, *, shell_turn: int) -> bool:
    return _is_build_placeholder(record, shell_turn=shell_turn, ship_class="freighter")


def _is_turn_warship_placeholder(record, *, shell_turn: int) -> bool:
    return _is_build_placeholder(record, shell_turn=shell_turn, ship_class="warship")


def _is_build_placeholder(record, *, shell_turn: int, ship_class: str) -> bool:
    acquisition = scoreboard_acquisition(record, shell_turn)
    return (
        isinstance(acquisition, BuildPlaceholderAcquisition)
        and acquisition.ship_class == ship_class
    )


def _ingest(sample_turn, turn):
    return terminal_fleet_snapshot(
        ensure_fleet_baseline(sample_turn.game.id, 1, turn), fleet_turn_context(turn)
    )


def _carried_to_turn(snapshot, turn):
    return replace(
        snapshot,
        turn=turn.settings.turn,
        players=[advance_ledger_to_turn(ledger, turn) for ledger in snapshot.players],
    )


def test_opening_reveal_unseen_owner_gets_the_starting_freighter(sample_turn):
    turn = _opening_turn(sample_turn, turn_number=2, freighters=1, capitalships=1)
    ledger = ledger_for_player(_ingest(sample_turn, turn), _OWNER_ID)

    starters = [
        record for record in _active(ledger) if _is_starting_freighter(record, shell_turn=2)
    ]
    assert len(starters) == 1
    assert starters[0].fields.hull == FleetFieldKnown(_STARTER_HULL_ID)
    assert starters[0].fields.engine == FleetFieldKnown(_STARTER_ENGINE_ID)
    assert starters[0].fields.built_turn == FleetFieldKnown(1)
    turn2_freighters = [
        record for record in ledger.records if _is_turn_freighter_placeholder(record, shell_turn=2)
    ]
    assert turn2_freighters == []
    warships = [
        record for record in _active(ledger) if _is_turn_warship_placeholder(record, shell_turn=2)
    ]
    assert len(warships) == 1


def test_opening_reveal_rows_decode_as_the_acquisitions_their_writers_record(sample_turn):
    turn = _opening_turn(sample_turn, turn_number=2, freighters=2, capitalships=1)
    ledger = ledger_for_player(_ingest(sample_turn, turn), _OWNER_ID)

    acquisitions = sorted(
        (scoreboard_acquisition(record, 2) for record in _active(ledger)),
        key=repr,
    )
    assert acquisitions == sorted(
        [
            BuildPlaceholderAcquisition(ship_class="freighter", segment_scoreboard_turn=2),
            BuildPlaceholderAcquisition(ship_class="warship", segment_scoreboard_turn=2),
            StartingInventoryAcquisition("freighter"),
        ],
        key=repr,
    )


def test_opening_reveal_extra_freighter_is_a_turn2_placeholder(sample_turn):
    turn = _opening_turn(sample_turn, turn_number=2, freighters=2, capitalships=0)
    ledger = ledger_for_player(_ingest(sample_turn, turn), _OWNER_ID)

    starters = [
        record for record in _active(ledger) if _is_starting_freighter(record, shell_turn=2)
    ]
    placeholders = [
        record for record in _active(ledger) if _is_turn_freighter_placeholder(record, shell_turn=2)
    ]
    assert len(starters) == 1
    assert len(placeholders) == 1


def test_opening_reveal_turn1_sighting_fills_the_starting_freighter(sample_turn):
    ship = _starter_ship(sample_turn)
    turn1 = _opening_turn(
        sample_turn,
        turn_number=1,
        freighters=0,
        capitalships=0,
        ships=(ship,),
    )
    carried = terminal_fleet_snapshot(
        ensure_fleet_baseline(sample_turn.game.id, 1, turn1),
        fleet_turn_context(turn1),
    )
    turn2 = _opening_turn(
        sample_turn,
        turn_number=2,
        freighters=1,
        capitalships=1,
        ships=(),
    )
    snapshot = terminal_fleet_snapshot(
        _carried_to_turn(carried, turn2),
        fleet_turn_context(turn2),
    )
    ledger = ledger_for_player(snapshot, _OWNER_ID)

    assert not any(_is_starting_freighter(record, shell_turn=2) for record in ledger.records)
    sighted = [
        record
        for record in _active(ledger)
        if record.fields.hull == FleetFieldKnown(_STARTER_HULL_ID)
        and record.fields.ship_id == FleetFieldKnown(ship.id)
    ]
    assert len(sighted) == 1
    assert sighted[0].fields.built_turn == FleetFieldKnown(1)


def test_accelerated_first_reliable_built_turn_one_freighter_still_seeds(sample_turn):
    opening = _opening_turn(sample_turn, turn_number=3, freighters=1, capitalships=0)
    turn = replace(opening, settings=replace(opening.settings, acceleratedturns=3))
    snapshot = ensure_fleet_baseline(sample_turn.game.id, 1, turn)
    ledger = ledger_for_player(snapshot, _OWNER_ID)
    ledger.records.append(
        FleetShipRecord(
            record_id="window-mdsf",
            fields=FleetShipRecordFields(
                built_turn=FleetFieldKnown(1),
                hull=FleetFieldKnown(_STARTER_HULL_ID),
            ),
        )
    )

    snapshot = terminal_fleet_snapshot(snapshot, fleet_turn_context(turn))

    starters = [
        record
        for record in ledger_for_player(snapshot, _OWNER_ID).records
        if _is_starting_freighter(record, shell_turn=3)
    ]
    assert len(starters) == 1
    assert starters[0].record_id != "window-mdsf"


def test_opening_reveal_reingest_keeps_one_starter_and_one_placeholder(sample_turn):
    turn = _opening_turn(sample_turn, turn_number=2, freighters=2, capitalships=0)
    snapshot = _ingest(sample_turn, turn)
    ledger = ledger_for_player(snapshot, _OWNER_ID)
    before = [
        (record.record_id, [event.event_id for event in record.events]) for record in ledger.records
    ]

    ingest_player_inferred_acquisitions(
        ledger, turn, game_id=snapshot.game_id, perspective=snapshot.perspective
    )

    after = [
        (record.record_id, [event.event_id for event in record.events]) for record in ledger.records
    ]
    assert after == before
    starters = [
        record for record in _active(ledger) if _is_starting_freighter(record, shell_turn=2)
    ]
    placeholders = [
        record for record in _active(ledger) if _is_turn_freighter_placeholder(record, shell_turn=2)
    ]
    assert len(starters) == 1
    assert len(placeholders) == 1


def test_opening_reveal_horwasp_sighted_mdsf_does_not_seed_a_second_starter(sample_turn):
    ship = _starter_ship(sample_turn)
    turn1 = _opening_turn(
        sample_turn,
        turn_number=1,
        freighters=0,
        capitalships=0,
        homeworld_has_starbase=False,
        race_id=HORWASP_RACE_ID,
        ships=(ship,),
    )
    carried = terminal_fleet_snapshot(
        ensure_fleet_baseline(sample_turn.game.id, 1, turn1),
        fleet_turn_context(turn1),
    )
    turn2 = _opening_turn(
        sample_turn,
        turn_number=2,
        freighters=1,
        capitalships=0,
        homeworld_has_starbase=False,
        race_id=HORWASP_RACE_ID,
        ships=(),
    )
    snapshot = terminal_fleet_snapshot(
        _carried_to_turn(carried, turn2),
        fleet_turn_context(turn2),
    )
    ledger = ledger_for_player(snapshot, _OWNER_ID)

    assert not any(_is_starting_freighter(record, shell_turn=2) for record in ledger.records)
    sighted = [
        record
        for record in _active(ledger)
        if record.fields.hull == FleetFieldKnown(_STARTER_HULL_ID)
        and record.fields.built_turn == FleetFieldKnown(1)
        and record.fields.ship_id == FleetFieldKnown(ship.id)
    ]
    assert len(sighted) == 1
    hull_matches = [
        record
        for record in _active(ledger)
        if record.fields.hull == FleetFieldKnown(_STARTER_HULL_ID)
    ]
    assert hull_matches == sighted


def test_opening_reveal_horwasp_without_starbase_still_gets_the_starting_freighter(sample_turn):
    turn = _opening_turn(
        sample_turn,
        turn_number=2,
        freighters=1,
        capitalships=0,
        homeworld_has_starbase=False,
        race_id=HORWASP_RACE_ID,
    )
    ledger = ledger_for_player(_ingest(sample_turn, turn), _OWNER_ID)

    starters = [
        record for record in _active(ledger) if _is_starting_freighter(record, shell_turn=2)
    ]
    placeholders = [
        record for record in ledger.records if _is_turn_freighter_placeholder(record, shell_turn=2)
    ]
    assert len(starters) == 1
    assert placeholders == []
