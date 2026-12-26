"""Shared helpers for fleet analytic tests."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from api.analytics.fleet.approximate_fleet import terminal_fleet_ledger
from api.analytics.fleet.disposition import ExactSetPinEvidence, retirable_record, retire_record
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import fleet_acquisition_ledger_to_json
from api.analytics.fleet.storage_migration import upgrade_legacy_fleet_turn_document
from api.analytics.fleet.turn_context import BoundFleetTurnReads, FleetTurnContext
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetEvidenceEvent,
    FleetFieldUnknown,
    FleetMaterializationProvenance,
    FleetRetiredLost,
    FleetRetirementOutcome,
    FleetShipClass,
    FleetShipRecord,
    FleetShipRecordFields,
    FleetTurnSnapshot,
    PersistedFleetLedger,
)
from api.concepts.ship_id_holds import OpeningStarterEvidence, ShipIdCensus
from api.models.game import TurnInfo
from api.serialization.turn import turn_info_from_json

if TYPE_CHECKING:
    from api.analytics.fleet.held_solutions import FleetInferenceMaterialization

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"


def single_ship_turn(
    *,
    turn_number: int,
    ship_id: int,
    owner_id: int,
    x: int,
    y: int,
    hull_id: int = 13,
    engine_id: int = 9,
    beam_id: int = 3,
    torpedoid: int = 6,
) -> TurnInfo:
    with open(ASSETS_DIR / "turn_sample.json") as handle:
        turn_data = json.load(handle)
    turn_data["settings"]["turn"] = turn_number
    turn_data["game"]["turn"] = turn_number
    turn_data["ships"] = [
        {
            "friendlycode": "tst",
            "name": "Test Ship",
            "warp": 9,
            "x": x,
            "y": y,
            "beams": 8,
            "bays": 6,
            "torps": 6,
            "mission": 0,
            "mission1target": 0,
            "mission2target": 0,
            "enemy": 0,
            "damage": 0,
            "crew": 100,
            "clans": 0,
            "neutronium": 0,
            "tritanium": 0,
            "duranium": 0,
            "molybdenum": 0,
            "supplies": 0,
            "ammo": 0,
            "megacredits": 0,
            "transferclans": 0,
            "transferneutronium": 0,
            "transferduranium": 0,
            "transfertritanium": 0,
            "transfermolybdenum": 0,
            "transfersupplies": 0,
            "transferammo": 0,
            "transfermegacredits": 0,
            "transfertargetid": 0,
            "transfertargettype": 0,
            "targetx": x,
            "targety": y,
            "mass": 100,
            "heading": 0,
            "turn": 1,
            "turnkilled": 0,
            "beamid": beam_id,
            "engineid": engine_id,
            "hullid": hull_id,
            "ownerid": owner_id,
            "torpedoid": torpedoid,
            "experience": 0,
            "infoturn": turn_number,
            "podhullid": 0,
            "podcargo": 0,
            "goal": 0,
            "goaltarget": 0,
            "goaltarget2": 0,
            "waypoints": [],
            "history": [],
            "iscloaked": False,
            "readystatus": 0,
            "id": ship_id,
        }
    ]
    return turn_info_from_json(turn_data)


def legacy_fleet_players_document(snapshot: FleetTurnSnapshot) -> dict[str, Any]:
    """Monolithic shared-turn document: one ``players`` array of ledger wires."""
    return {
        "analyticId": snapshot.analytic_id,
        "gameId": snapshot.game_id,
        "perspective": snapshot.perspective,
        "turn": snapshot.turn,
        "materializationVersion": snapshot.materialization_version,
        "players": [fleet_acquisition_ledger_to_json(player) for player in snapshot.players],
    }


def legacy_fleet_ledgers_document(snapshot: FleetTurnSnapshot) -> dict[str, Any]:
    """Shared-turn ``ledgers`` map from upgrading the monolithic ``players`` document."""
    return upgrade_legacy_fleet_turn_document(legacy_fleet_players_document(snapshot))


def put_non_final_snapshot(
    persistence: FleetSnapshotPersistenceService,
    snapshot: FleetTurnSnapshot,
) -> None:
    """Store each player ledger of ``snapshot`` at its turn, not ensure-final."""
    for ledger in snapshot.players:
        persistence.put_ledger(
            snapshot.game_id,
            snapshot.perspective,
            snapshot.turn,
            ledger.player_id,
            PersistedFleetLedger(ledger=ledger, provenance=FleetMaterializationProvenance()),
        )


def ledger_for_player(snapshot: FleetTurnSnapshot, player_id: int) -> FleetAcquisitionLedger:
    for ledger in snapshot.players:
        if ledger.player_id == player_id:
            return ledger
    raise AssertionError(f"missing player ledger {player_id}")


def terminal_fleet_snapshot(
    snapshot: FleetTurnSnapshot,
    turn_context: FleetTurnContext,
    *,
    inference_materialization: FleetInferenceMaterialization | None = None,
) -> FleetTurnSnapshot:
    """Every ledger of ``snapshot`` replaced by its terminal ledger at the context's shell turn."""
    return replace(
        snapshot,
        turn=turn_context.turn.settings.turn,
        players=[
            terminal_fleet_ledger(
                ledger,
                turn_context,
                game_id=snapshot.game_id,
                perspective=snapshot.perspective,
                inference_materialization=inference_materialization,
            )
            for ledger in snapshot.players
        ],
    )


def final_fleet_ledger(player_id: int) -> PersistedFleetLedger:
    """An empty ensure-final ledger of one player."""
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=player_id),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
    )


def retire_ledger_record(
    ledger: FleetAcquisitionLedger,
    record_id: str,
    outcome: FleetRetirementOutcome = FleetRetiredLost(),
    *,
    turn: int = 1,
    ship_class: FleetShipClass = "warship",
) -> FleetShipRecord:
    """Retire one active record of ``ledger`` through the production setter.

    Charged to the departure at ``turn`` when it has room in ``ship_class``,
    else unbacked.
    """
    retirable = retirable_record(ledger, record_id, ship_class, {})
    if retirable is None:
        raise AssertionError(f"record {record_id} is not retirable as a {ship_class}")
    retire_record(
        ledger,
        retirable,
        outcome,
        turn=turn,
        evidence=ExactSetPinEvidence(candidate_receivers=None, sighting=None),
    )
    return retirable.record


def unobserved_placeholder(
    record_id: str,
    ship_class: FleetShipClass,
    *,
    built_scoreboard_turn: int,
) -> FleetShipRecord:
    """An active scoreboard-built row of one class, never sighted and with no ship id."""
    return FleetShipRecord(
        record_id=record_id,
        fields=FleetShipRecordFields(ship_id=FleetFieldUnknown()),
        events=[
            FleetEvidenceEvent(
                event_id=str(uuid.uuid4()),
                kind="scoreboard_delta",
                turn=built_scoreboard_turn,
                source="scoreboard",
                payload={
                    "shipClass": ship_class,
                    "warshipDelta": 1 if ship_class == "warship" else 0,
                    "freighterDelta": 1 if ship_class == "freighter" else 0,
                    "segmentScoreboardTurn": built_scoreboard_turn,
                },
            )
        ],
    )


def fleet_turn_context(
    turn: TurnInfo,
    *,
    censuses: Mapping[int, ShipIdCensus] | None = None,
    opening_starter_evidence: OpeningStarterEvidence | None = None,
) -> FleetTurnContext:
    """The fleet turn context for shell turn ``turn``.

    Its ship id holds read only ``censuses`` (none by default) and
    ``opening_starter_evidence`` (none by default).
    """
    stored_censuses = dict(censuses or {})
    return FleetTurnContext.build(
        turn,
        BoundFleetTurnReads(
            load_turn={turn.settings.turn: turn}.get,
            ship_id_census=stored_censuses.get,
            opening_starter_evidence=lambda: opening_starter_evidence,
        ),
    )


def refuse_whole_ledger_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test when it loads a stored ledger rather than its metadata."""

    def refused_read(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("read the stored ledger's metadata, not the whole ledger")

    for read in ("get_ledger", "peek_ledger"):
        monkeypatch.setattr(FleetSnapshotPersistenceService, read, refused_read)


def delete_ledger_and_notify(
    persistence: FleetSnapshotPersistenceService,
    game_id: int,
    perspective: int,
    turn: int,
    player_id: int,
) -> None:
    """Delete one player's ledger, if stored, and send the fleet-age removal it defers."""
    deleted = persistence.delete_player_ledgers(game_id, perspective, player_id, (turn,))
    if deleted.deferred_notification is not None:
        deleted.deferred_notification()
