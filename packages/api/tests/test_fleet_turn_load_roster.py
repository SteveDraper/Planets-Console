"""Turn-load fleet roster: stored ledgers and sightings before the chain."""

from __future__ import annotations

from dataclasses import replace

from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.fleet.fleet_table_player_run import (
    FleetLedgerWireProgressTracker,
    FleetPlayerStreamSession,
)
from api.analytics.fleet.fleet_table_stream_registry import controller_for_scope
from api.analytics.fleet.fleet_table_stream_rows import (
    CachedCompletePlayerAdmission,
    RosterThenScheduleAdmission,
    iter_fleet_table_stream_events,
    resolve_player_stream_admission,
)
from api.analytics.fleet.fleet_table_stream_scheduler import (
    _node_complete_stream_events,
    reset_fleet_table_stream_scheduler_for_tests,
)
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.military_estimate import fleet_ship_military_estimate_2x
from api.analytics.fleet.motion_wire import fleet_ship_motion_wire
from api.analytics.fleet.observation_ingest import turn_load_sighting_ledger
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetFieldKnown,
    FleetMaterializationProvenance,
    FleetShipRecord,
    FleetShipRecordFields,
    PersistedFleetLedger,
    PersistedLedgerPaint,
)
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.fleet_table_stream_test_helpers import (
    query_context_for_fleet_services,
    registration_submitting_nothing,
)


def _living_ships(turn, player_id: int):
    return [ship for ship in turn.ships if ship.turnkilled == 0 and ship.ownerid == player_id]


def _services(turn):
    return build_ephemeral_fleet_compute_services(
        turn,
        persistence=memory_fleet_persistence(),
        game_id=turn.game.id,
        perspective=turn.player.id,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )


def _stored_ship_ledger(turn, player_id: int) -> PersistedFleetLedger:
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(
            player_id=player_id,
            player_name="Stored",
            records=[
                FleetShipRecord(
                    record_id="stored-ship",
                    fields=FleetShipRecordFields(ship_id=FleetFieldKnown(4242)),
                )
            ],
        ),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
    )


def _paint_ledger(admission) -> dict[str, object]:
    assert isinstance(admission, RosterThenScheduleAdmission)
    event = admission.events[0]
    assert event["type"] == "roster_paint"
    ledger = event["ledger"]
    assert isinstance(ledger, dict)
    return ledger


def _painted_ship_ids(event: dict[str, object]) -> list[int]:
    assert event["paint"] == "sightings"
    return [record["fields"]["shipId"]["value"] for record in event["ledger"]["records"]]


def _record_schedules(monkeypatch) -> list[FleetPlayerStreamSession]:
    """Record each session a fleet row schedules; its run submits nothing."""
    scheduled: list[FleetPlayerStreamSession] = []

    def schedule(_scheduler, **kwargs):
        session = FleetPlayerStreamSession(
            player_id=kwargs["player_id"],
            turn=kwargs["turn"],
            game_id=kwargs["game_id"],
            perspective=kwargs["perspective"],
        )
        scheduled.append(session)
        return registration_submitting_nothing(session)

    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_controller.schedule_fleet_player_run",
        schedule,
    )
    return scheduled


def test_generation_behind_ledger_is_painted_before_scheduling(sample_turn):
    services = _services(sample_turn)
    player_id = sample_turn.scores[0].ownerid
    turn_number = sample_turn.settings.turn
    services.persistence.put_ledger(
        sample_turn.game.id,
        sample_turn.player.id,
        turn_number,
        player_id,
        _stored_ship_ledger(sample_turn, player_id),
    )
    services.persistence._evidence_mark_store.bump_durable(
        sample_turn.game.id,
        sample_turn.player.id,
        player_id,
        turn_number,
    )
    stored = services.persistence.get_ledger(
        sample_turn.game.id,
        sample_turn.player.id,
        turn_number,
        player_id,
    )
    assert stored is not None
    assert not services.persistence.ledger_is_ensure_final(
        sample_turn.game.id,
        sample_turn.player.id,
        turn_number,
        player_id,
        stored,
    )

    admission = resolve_player_stream_admission(
        services.persistence,
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        turn_number=turn_number,
        player_id=player_id,
        turn=sample_turn,
    )

    ledger = _paint_ledger(admission)
    assert admission.events[0]["paint"] == "ledger"
    assert admission.events[0]["evidenceGaps"] == ["fleet_history_behind_mark"]
    records = ledger["records"]
    assert isinstance(records, list)
    assert records[0]["recordId"] == "stored-ship"
    assert records[0]["fields"]["shipId"] == {"kind": "known", "value": 4242}
    assert "possiblyLost" not in records[0]["qualifiers"]
    assert "alibi" not in records[0]["qualifiers"]


def test_missing_ledger_lists_this_turn_sightings_in_turn_file_order(sample_turn):
    services = _services(sample_turn)
    player_id = next(
        player_id
        for player_id in {ship.ownerid for ship in sample_turn.ships}
        if _living_ships(sample_turn, player_id)
    )
    ships = _living_ships(sample_turn, player_id)
    full_information = player_id == sample_turn.player.id

    admission = resolve_player_stream_admission(
        services.persistence,
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        turn_number=sample_turn.settings.turn,
        player_id=player_id,
        turn=sample_turn,
    )

    ledger = _paint_ledger(admission)
    assert admission.events[0]["paint"] == "sightings"
    assert "evidenceGaps" not in admission.events[0]
    records = ledger["records"]
    assert isinstance(records, list)
    painted_ids = [record["fields"]["shipId"]["value"] for record in records]
    assert painted_ids == [ship.id for ship in ships]
    for ship, record in zip(ships, records, strict=True):
        qualifiers = record["qualifiers"]
        assert "possiblyLost" not in qualifiers
        assert "alibi" not in qualifiers
        hull = record["fields"]["hull"]
        if ship.hullid > 0:
            assert hull == {"kind": "known", "value": ship.hullid}
        else:
            assert hull["kind"] == "unknown"
        if not full_information and ship.engineid <= 0:
            assert record["fields"]["engine"]["kind"] == "unknown"


def test_zero_sightings_paint_an_empty_roster(sample_turn):
    services = _services(sample_turn)
    owners = {ship.ownerid for ship in sample_turn.ships if ship.turnkilled == 0}
    player_id = next(player.id for player in sample_turn.players if player.id not in owners)

    admission = resolve_player_stream_admission(
        services.persistence,
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        turn_number=sample_turn.settings.turn,
        player_id=player_id,
        turn=sample_turn,
    )

    ledger = _paint_ledger(admission)
    assert admission.events[0]["paint"] == "sightings"
    assert ledger["records"] == []


def test_stored_empty_final_ledger_stays_cached_complete(sample_turn):
    services = _services(sample_turn)
    player_id = sample_turn.scores[0].ownerid
    services.persistence.put_ledger(
        sample_turn.game.id,
        sample_turn.player.id,
        sample_turn.settings.turn,
        player_id,
        PersistedFleetLedger(
            ledger=FleetAcquisitionLedger(player_id=player_id, player_name="Empty"),
            provenance=FleetMaterializationProvenance(
                turn_evidence_at_n=True,
                prior_ledger_at_n_minus_1=True,
            ),
        ),
    )

    admission = resolve_player_stream_admission(
        services.persistence,
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        turn_number=sample_turn.settings.turn,
        player_id=player_id,
        turn=sample_turn,
    )

    assert isinstance(admission, CachedCompletePlayerAdmission)
    ledger_event = next(event for event in admission.events if event["type"] == "ledger_updated")
    complete = next(event for event in admission.events if event["type"] == "complete")
    assert ledger_event["ledger"]["records"] == []
    assert ledger_event["replacesTurnLoad"] is True
    assert ledger_event["evidenceGaps"] == []
    assert complete["isFinal"] is True


def test_admission_reads_the_mark_once_for_ensure_final_and_gaps(sample_turn, monkeypatch):
    services = _services(sample_turn)
    player_id = sample_turn.scores[0].ownerid
    turn_number = sample_turn.settings.turn
    services.persistence.put_ledger(
        sample_turn.game.id,
        sample_turn.player.id,
        turn_number,
        player_id,
        _stored_ship_ledger(sample_turn, player_id),
    )
    services.persistence._evidence_mark_store.bump_durable(
        sample_turn.game.id,
        sample_turn.player.id,
        player_id,
        turn_number,
    )
    reads: list[int] = []
    real_mark = services.persistence.evidence_mark

    def counted_mark(game_id: int, perspective: int, mark_player_id: int):
        reads.append(mark_player_id)
        return real_mark(game_id, perspective, mark_player_id)

    monkeypatch.setattr(services.persistence, "evidence_mark", counted_mark)

    admission = resolve_player_stream_admission(
        services.persistence,
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        turn_number=turn_number,
        player_id=player_id,
        turn=sample_turn,
    )

    assert isinstance(admission, RosterThenScheduleAdmission)
    assert reads == [player_id]


def test_stream_yields_stored_ledger_without_running_the_chain(
    sample_turn, monkeypatch, make_fleet_table_stream_scheduler
):
    services = _services(sample_turn)
    player_id = sample_turn.scores[0].ownerid
    turn_number = sample_turn.settings.turn
    services.persistence.put_ledger(
        sample_turn.game.id,
        sample_turn.player.id,
        turn_number,
        player_id,
        _stored_ship_ledger(sample_turn, player_id),
    )
    services.persistence._evidence_mark_store.bump_durable(
        sample_turn.game.id,
        sample_turn.player.id,
        player_id,
        turn_number,
    )
    scheduled = _record_schedules(monkeypatch)
    reset_fleet_table_stream_scheduler_for_tests()
    stream = iter_fleet_table_stream_events(
        sample_turn,
        (player_id,),
        reload_host_turn=lambda: sample_turn,
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        fleet_services=services,
        persistence=services.persistence,
        scheduler=make_fleet_table_stream_scheduler(),
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )
    try:
        first = next(stream)
    finally:
        stream.close()

    assert [session.player_id for session in scheduled] == [player_id]
    assert first["type"] == "roster_paint"
    assert first["paint"] == "ledger"
    assert first["ledger"]["records"][0]["recordId"] == "stored-ship"


def test_a_rescheduled_row_paints_and_runs_from_the_reloaded_turn(
    sample_turn, monkeypatch, make_fleet_table_stream_scheduler
):
    services = _services(sample_turn)
    living = next(ship for ship in sample_turn.ships if ship.turnkilled == 0)
    player_id = living.ownerid
    restored_turn = replace(sample_turn, ships=[living])
    opened_ship_ids = [ship.id for ship in _living_ships(sample_turn, player_id)]
    assert opened_ship_ids != [living.id]
    scheduled = _record_schedules(monkeypatch)
    stream = iter_fleet_table_stream_events(
        sample_turn,
        (player_id,),
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        fleet_services=services,
        persistence=services.persistence,
        scheduler=make_fleet_table_stream_scheduler(),
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
        reload_host_turn=lambda: restored_turn,
    )
    try:
        opened = next(stream)
        controller = controller_for_scope(
            FleetTableStreamScope(
                sample_turn.game.id, sample_turn.player.id, sample_turn.settings.turn
            )
        )
        assert controller is not None
        assert controller.reschedule_player(player_id)
        [repainted] = controller.drain_pending_wire_events()
    finally:
        stream.close()

    assert _painted_ship_ids(opened) == opened_ship_ids
    assert _painted_ship_ids(repainted) == [living.id]
    assert scheduled[-1].turn is restored_turn


def test_earlier_turn_progress_does_not_replace_the_turn_load_roster(sample_turn):
    player_id = sample_turn.scores[0].ownerid
    persisted = PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=player_id, player_name="Prior"),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
    )
    paint = PersistedLedgerPaint(
        stored=persisted,
        evidence_gaps=frozenset({EvidenceGapKind.FLEET_HISTORY_BEHIND_MARK}),
    )
    tracker = FleetLedgerWireProgressTracker(host_turn=sample_turn)
    events = _node_complete_stream_events(
        scope_turn=sample_turn.settings.turn - 1,
        host_turn_number=sample_turn.settings.turn,
        tracker=tracker,
        paint=paint,
        session_turn=sample_turn,
        cancelled=False,
    )
    updated = [event for event in events if event.get("type") == "ledger_updated"]
    assert updated
    assert updated[0]["replacesTurnLoad"] is False
    assert "evidenceGaps" not in updated[0]

    host_events = _node_complete_stream_events(
        scope_turn=sample_turn.settings.turn,
        host_turn_number=sample_turn.settings.turn,
        tracker=FleetLedgerWireProgressTracker(host_turn=sample_turn),
        paint=paint,
        session_turn=sample_turn,
        cancelled=False,
    )
    host_updated = [event for event in host_events if event.get("type") == "ledger_updated"]
    assert host_updated
    assert host_updated[0]["replacesTurnLoad"] is True
    assert host_updated[0]["evidenceGaps"] == ["fleet_history_behind_mark"]


def test_turn_load_paint_does_not_read_a_previous_turn_ledger(sample_turn):
    services = _services(sample_turn)
    player_id = next(
        player_id
        for player_id in {ship.ownerid for ship in sample_turn.ships}
        if _living_ships(sample_turn, player_id)
    )
    turn_number = sample_turn.settings.turn
    services.persistence.put_ledger(
        sample_turn.game.id,
        sample_turn.player.id,
        turn_number - 1,
        player_id,
        _stored_ship_ledger(sample_turn, player_id),
    )

    admission = resolve_player_stream_admission(
        services.persistence,
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        turn_number=turn_number,
        player_id=player_id,
        turn=sample_turn,
    )

    ledger = _paint_ledger(admission)
    assert admission.events[0]["paint"] == "sightings"
    records = ledger["records"]
    assert isinstance(records, list)
    assert [record["recordId"] for record in records] == [
        f"turn-load-{ship.id}" for ship in _living_ships(sample_turn, player_id)
    ]
    assert "stored-ship" not in {record["recordId"] for record in records}


def test_sighting_paint_attaches_map_estimate_and_motion_without_filling_fields(sample_turn):
    source = next(ship for ship in sample_turn.ships if ship.turnkilled == 0)
    hull = next(hull for hull in sample_turn.hulls if hull.id > 0 and hull.beams > 0)
    other_id = next(
        (player.id for player in sample_turn.players if player.id != sample_turn.player.id),
        sample_turn.player.id + 1,
    )
    underway = replace(
        source,
        ownerid=other_id,
        hullid=hull.id,
        engineid=0,
        beamid=0,
        beams=0,
        torpedoid=0,
        torps=0,
        warp=4,
        targetx=source.x + 40,
        targety=source.y,
        heading=-1,
    )
    turn = replace(
        sample_turn,
        ships=[underway if ship.id == source.id else ship for ship in sample_turn.ships],
    )
    services = _services(turn)
    admission = resolve_player_stream_admission(
        services.persistence,
        game_id=turn.game.id,
        perspective=turn.player.id,
        turn_number=turn.settings.turn,
        player_id=other_id,
        turn=turn,
    )

    ledger_wire = _paint_ledger(admission)
    assert admission.events[0]["paint"] == "sightings"
    records = ledger_wire["records"]
    assert isinstance(records, list)
    painted = next(
        record for record in records if record["fields"]["shipId"]["value"] == underway.id
    )
    domain = next(
        record
        for record in turn_load_sighting_ledger(turn, other_id, perspective=turn.player.id).records
        if record.record_id == f"turn-load-{underway.id}"
    )
    assert painted["fields"]["engine"] == {"kind": "unknown"}
    assert painted["fields"]["beams"] == {"kind": "unknown"}
    assert painted["fields"]["launchers"] == {"kind": "unknown"}
    assert painted["fields"]["hull"] == {"kind": "known", "value": underway.hullid}
    estimate = fleet_ship_military_estimate_2x(domain, turn=turn)
    assert estimate is not None
    assert painted["militaryEstimate2x"] == estimate
    motion = fleet_ship_motion_wire(domain, turn=turn)
    assert motion is not None
    assert painted["motion"] == motion
    assert motion["warp"] == 4
    last_seen = painted["lastSeen"]
    assert isinstance(last_seen, dict)
    assert last_seen["turn"] == turn.settings.turn
    assert last_seen["x"] == underway.x
    assert last_seen["y"] == underway.y
