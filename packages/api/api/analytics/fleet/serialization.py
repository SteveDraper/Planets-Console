"""JSON codecs for fleet analytic domain types."""

from __future__ import annotations

from typing import Any, get_args

from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.types import (
    FLEET_BOUNDED_OPERATORS,
    FLEET_EVIDENCE_EVENT_KINDS,
    FLEET_SHIP_DISPOSITIONS,
    FleetAcquisitionLedger,
    FleetAlibi,
    FleetBuildOptionSet,
    FleetCountDiscrepancy,
    FleetEvidenceEvent,
    FleetEvidenceMark,
    FleetFieldBounded,
    FleetFieldConstraint,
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
    FleetRetirementOutcome,
    FleetRetirementSource,
    FleetRowQualifiers,
    FleetScoreboardDeparture,
    FleetShipClass,
    FleetShipRecord,
    FleetShipRecordFields,
    FleetTurnSnapshot,
    PersistedFleetLedger,
    PersistedLedgerMetadata,
    PersistedLedgerPaint,
)
from api.analytics.turn_roster import iter_turn_players
from api.exceptions import ValidationError
from api.models.game import TurnInfo
from api.serialization.evidence_gaps import evidence_gaps_from_wire, evidence_gaps_to_wire


def _require_object_list(raw: object, *, field_name: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValidationError(f"{field_name} must be a list")
    entries: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValidationError(f"{field_name}[{index}] must be an object")
        entries.append(item)
    return entries


def _require_int(raw: object, *, field_name: str) -> int:
    if not isinstance(raw, int) or isinstance(raw, bool):
        raise ValidationError(f"{field_name} must be an int")
    return raw


def append_fleet_evidence_event(
    record: FleetShipRecord,
    event: FleetEvidenceEvent,
) -> None:
    """Append one evidence event to a ship record timeline."""
    record.events.append(event)


def fleet_field_constraint_to_json(constraint: FleetFieldConstraint) -> dict[str, Any]:
    if isinstance(constraint, FleetFieldKnown):
        return {"kind": "known", "value": constraint.value}
    if isinstance(constraint, FleetFieldUnknown):
        return {"kind": "unknown"}
    if isinstance(constraint, FleetFieldBounded):
        return {
            "kind": "bounded",
            "operator": constraint.operator,
            "value": constraint.value,
        }
    if isinstance(constraint, FleetFieldOptions):
        return {"kind": "options", "values": list(constraint.values)}
    if isinstance(constraint, FleetFieldRegion):
        payload: dict[str, Any] = {"kind": "region"}
        if constraint.planet_ids:
            payload["planetIds"] = list(constraint.planet_ids)
        if constraint.starbase_coords:
            payload["starbaseCoords"] = [
                {"x": coord.x, "y": coord.y} for coord in constraint.starbase_coords
            ]
        if constraint.overlay_id is not None:
            payload["overlayId"] = constraint.overlay_id
        return payload
    raise TypeError(f"unsupported fleet field constraint: {type(constraint).__name__}")


def fleet_field_constraint_from_json(data: dict[str, Any]) -> FleetFieldConstraint:
    kind = data.get("kind")
    if kind == "known":
        value = data.get("value")
        if not isinstance(value, (int, str, float, bool)):
            raise ValidationError("fleet field constraint known value must be scalar")
        return FleetFieldKnown(value=value)
    if kind == "unknown":
        return FleetFieldUnknown()
    if kind == "bounded":
        operator = data.get("operator")
        value = data.get("value")
        if operator not in FLEET_BOUNDED_OPERATORS:
            raise ValidationError("fleet field constraint bounded operator is invalid")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValidationError("fleet field constraint bounded value must be numeric")
        return FleetFieldBounded(operator=operator, value=value)
    if kind == "options":
        raw_values = data.get("values")
        if not isinstance(raw_values, list) or not raw_values:
            raise ValidationError("fleet field constraint options requires non-empty values")
        values: list[int | str] = []
        for entry in raw_values:
            if not isinstance(entry, (int, str)) or isinstance(entry, bool):
                raise ValidationError("fleet field constraint options values must be int or str")
            values.append(entry)
        return FleetFieldOptions(values=tuple(values))
    if kind == "region":
        planet_ids_raw = data.get("planetIds", [])
        if not isinstance(planet_ids_raw, list):
            raise ValidationError("fleet field constraint region planetIds must be a list")
        planet_ids: list[int] = []
        for planet_id in planet_ids_raw:
            if not isinstance(planet_id, int) or isinstance(planet_id, bool):
                raise ValidationError("fleet field constraint region planetIds must be integers")
            planet_ids.append(planet_id)

        starbase_coords_raw = data.get("starbaseCoords", [])
        if not isinstance(starbase_coords_raw, list):
            raise ValidationError("fleet field constraint region starbaseCoords must be a list")
        starbase_coords: list[FleetFieldRegionStarbaseCoord] = []
        for coord in starbase_coords_raw:
            if not isinstance(coord, dict):
                raise ValidationError(
                    "fleet field constraint region starbaseCoords entries must be objects"
                )
            x = coord.get("x")
            y = coord.get("y")
            if not isinstance(x, int) or isinstance(x, bool):
                raise ValidationError("fleet field constraint region starbaseCoords x must be int")
            if not isinstance(y, int) or isinstance(y, bool):
                raise ValidationError("fleet field constraint region starbaseCoords y must be int")
            starbase_coords.append(FleetFieldRegionStarbaseCoord(x=x, y=y))

        overlay_id = data.get("overlayId")
        if overlay_id is not None and not isinstance(overlay_id, str):
            raise ValidationError("fleet field constraint region overlayId must be a string")

        if not planet_ids and not starbase_coords and overlay_id is None:
            raise ValidationError("fleet field constraint region requires at least one locator")

        return FleetFieldRegion(
            planet_ids=tuple(planet_ids),
            starbase_coords=tuple(starbase_coords),
            overlay_id=overlay_id,
        )
    raise ValidationError(f"unknown fleet field constraint kind: {kind!r}")


def fleet_build_option_set_to_json(option_set: FleetBuildOptionSet) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "label": option_set.label,
        "solutionRankWeight": option_set.solution_rank_weight,
        "beamCount": option_set.beam_count,
        "launcherCount": option_set.launcher_count,
    }
    if option_set.combo_id is not None:
        payload["comboId"] = option_set.combo_id
    if option_set.hull_id is not None:
        payload["hullId"] = option_set.hull_id
    if option_set.engine_id is not None:
        payload["engineId"] = option_set.engine_id
    if option_set.beam_id is not None:
        payload["beamId"] = option_set.beam_id
    if option_set.torp_id is not None:
        payload["torpId"] = option_set.torp_id
    if option_set.military_score_delta_2x_min is not None:
        payload["militaryScoreDelta2xMin"] = option_set.military_score_delta_2x_min
    if option_set.military_score_delta_2x_max is not None:
        payload["militaryScoreDelta2xMax"] = option_set.military_score_delta_2x_max
    return payload


def fleet_build_option_set_from_json(data: dict[str, Any]) -> FleetBuildOptionSet:
    combo_id = data.get("comboId")
    if combo_id is not None and not isinstance(combo_id, str):
        raise ValidationError("fleet build option set comboId must be a string")

    label = data.get("label", "")
    if not isinstance(label, str):
        raise ValidationError("fleet build option set label must be a string")

    solution_rank_weight = data.get("solutionRankWeight", 0)
    if not isinstance(solution_rank_weight, int) or isinstance(solution_rank_weight, bool):
        raise ValidationError("fleet build option set solutionRankWeight must be an int")

    beam_count = data.get("beamCount")
    if beam_count is not None and (not isinstance(beam_count, int) or isinstance(beam_count, bool)):
        raise ValidationError("fleet build option set beamCount must be an int or null")

    launcher_count = data.get("launcherCount")
    if launcher_count is not None and (
        not isinstance(launcher_count, int) or isinstance(launcher_count, bool)
    ):
        raise ValidationError("fleet build option set launcherCount must be an int or null")

    hull_id = data.get("hullId")
    if hull_id is not None and (not isinstance(hull_id, int) or isinstance(hull_id, bool)):
        raise ValidationError("fleet build option set hullId must be an int")

    engine_id = data.get("engineId")
    if engine_id is not None and (not isinstance(engine_id, int) or isinstance(engine_id, bool)):
        raise ValidationError("fleet build option set engineId must be an int")

    beam_id = data.get("beamId")
    if beam_id is not None and (not isinstance(beam_id, int) or isinstance(beam_id, bool)):
        raise ValidationError("fleet build option set beamId must be an int")

    torp_id = data.get("torpId")
    if torp_id is not None and (not isinstance(torp_id, int) or isinstance(torp_id, bool)):
        raise ValidationError("fleet build option set torpId must be an int")

    military_score_delta_2x_min = data.get("militaryScoreDelta2xMin")
    if military_score_delta_2x_min is not None and (
        not isinstance(military_score_delta_2x_min, int)
        or isinstance(military_score_delta_2x_min, bool)
    ):
        raise ValidationError(
            "fleet build option set militaryScoreDelta2xMin must be an int or null"
        )

    military_score_delta_2x_max = data.get("militaryScoreDelta2xMax")
    if military_score_delta_2x_max is not None and (
        not isinstance(military_score_delta_2x_max, int)
        or isinstance(military_score_delta_2x_max, bool)
    ):
        raise ValidationError(
            "fleet build option set militaryScoreDelta2xMax must be an int or null"
        )

    return FleetBuildOptionSet(
        combo_id=combo_id,
        label=label,
        solution_rank_weight=solution_rank_weight,
        hull_id=hull_id,
        engine_id=engine_id,
        beam_id=beam_id,
        torp_id=torp_id,
        beam_count=beam_count,
        launcher_count=launcher_count,
        military_score_delta_2x_min=military_score_delta_2x_min,
        military_score_delta_2x_max=military_score_delta_2x_max,
    )


def fleet_last_seen_to_json(last_seen: FleetLastSeen) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "turn": last_seen.turn,
        "x": last_seen.x,
        "y": last_seen.y,
    }
    if last_seen.planet_id is not None:
        payload["planetId"] = last_seen.planet_id
    return payload


def fleet_last_seen_from_json(data: dict[str, Any]) -> FleetLastSeen:
    turn = data.get("turn")
    x = data.get("x")
    y = data.get("y")
    if not isinstance(turn, int) or isinstance(turn, bool):
        raise ValidationError("fleet last seen turn must be an int")
    if not isinstance(x, int) or isinstance(x, bool):
        raise ValidationError("fleet last seen x must be an int")
    if not isinstance(y, int) or isinstance(y, bool):
        raise ValidationError("fleet last seen y must be an int")
    planet_id = data.get("planetId")
    if planet_id is not None and (not isinstance(planet_id, int) or isinstance(planet_id, bool)):
        raise ValidationError("fleet last seen planetId must be an int")
    return FleetLastSeen(turn=turn, x=x, y=y, planet_id=planet_id)


def fleet_row_qualifiers_to_json(qualifiers: FleetRowQualifiers) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if qualifiers.possibly_lost is not None:
        payload["possiblyLost"] = {
            "sinceTurn": qualifiers.possibly_lost.since_turn,
            "source": qualifiers.possibly_lost.source,
        }
    if qualifiers.alibi is not None:
        payload["alibi"] = {
            "afterTurn": qualifiers.alibi.after_turn,
            "sightingTurn": qualifiers.alibi.sighting_turn,
            "source": qualifiers.alibi.source,
        }
    return payload


def fleet_row_qualifiers_from_json(data: dict[str, Any]) -> FleetRowQualifiers:
    possibly_lost_raw = data.get("possiblyLost")
    possibly_lost: FleetPossiblyLost | None = None
    if possibly_lost_raw is not None:
        if not isinstance(possibly_lost_raw, dict):
            raise ValidationError("fleet qualifiers possiblyLost must be an object")
        since_turn = possibly_lost_raw.get("sinceTurn")
        if not isinstance(since_turn, int) or isinstance(since_turn, bool):
            raise ValidationError("fleet qualifiers possiblyLost sinceTurn must be an int")
        source = possibly_lost_raw.get("source", "")
        if not isinstance(source, str):
            raise ValidationError("fleet qualifiers possiblyLost source must be a string")
        possibly_lost = FleetPossiblyLost(since_turn=since_turn, source=source)

    alibi_raw = data.get("alibi")
    alibi: FleetAlibi | None = None
    if alibi_raw is not None:
        if not isinstance(alibi_raw, dict):
            raise ValidationError("fleet qualifiers alibi must be an object")
        after_turn = alibi_raw.get("afterTurn")
        sighting_turn = alibi_raw.get("sightingTurn")
        if not isinstance(after_turn, int) or isinstance(after_turn, bool):
            raise ValidationError("fleet qualifiers alibi afterTurn must be an int")
        if not isinstance(sighting_turn, int) or isinstance(sighting_turn, bool):
            raise ValidationError("fleet qualifiers alibi sightingTurn must be an int")
        source = alibi_raw.get("source", "")
        if not isinstance(source, str):
            raise ValidationError("fleet qualifiers alibi source must be a string")
        alibi = FleetAlibi(
            after_turn=after_turn,
            sighting_turn=sighting_turn,
            source=source,
        )

    return FleetRowQualifiers(possibly_lost=possibly_lost, alibi=alibi)


def fleet_evidence_event_to_json(event: FleetEvidenceEvent) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "eventId": event.event_id,
        "kind": event.kind,
        "turn": event.turn,
        "source": event.source,
    }
    if event.payload:
        payload["payload"] = event.payload
    return payload


def fleet_evidence_event_from_json(data: dict[str, Any]) -> FleetEvidenceEvent:
    event_id = data.get("eventId")
    kind = data.get("kind")
    turn = data.get("turn")
    source = data.get("source")
    if not isinstance(event_id, str):
        raise ValidationError("fleet evidence event eventId must be a string")
    if not isinstance(kind, str):
        raise ValidationError("fleet evidence event kind must be a string")
    if kind not in FLEET_EVIDENCE_EVENT_KINDS:
        raise ValidationError("fleet evidence event kind is invalid")
    if not isinstance(turn, int) or isinstance(turn, bool):
        raise ValidationError("fleet evidence event turn must be an int")
    if not isinstance(source, str):
        raise ValidationError("fleet evidence event source must be a string")
    payload = data.get("payload", {})
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValidationError("fleet evidence event payload must be an object")
    return FleetEvidenceEvent(
        event_id=event_id,
        kind=kind,
        turn=turn,
        source=source,
        payload=payload,
    )


def fleet_ship_record_fields_to_json(fields: FleetShipRecordFields) -> dict[str, Any]:
    return {
        "shipId": fleet_field_constraint_to_json(fields.ship_id),
        "hull": fleet_field_constraint_to_json(fields.hull),
        "engine": fleet_field_constraint_to_json(fields.engine),
        "beams": fleet_field_constraint_to_json(fields.beams),
        "launchers": fleet_field_constraint_to_json(fields.launchers),
        "builtTurn": fleet_field_constraint_to_json(fields.built_turn),
        "location": fleet_field_constraint_to_json(fields.location),
    }


def fleet_ship_record_fields_from_json(data: dict[str, Any]) -> FleetShipRecordFields:
    return FleetShipRecordFields(
        ship_id=_required_field_constraint(data, "shipId"),
        hull=_required_field_constraint(data, "hull"),
        engine=_required_field_constraint(data, "engine"),
        beams=_required_field_constraint(data, "beams"),
        launchers=_required_field_constraint(data, "launchers"),
        built_turn=_required_field_constraint(data, "builtTurn"),
        location=_required_field_constraint(data, "location"),
    )


def _required_field_constraint(data: dict[str, Any], key: str) -> FleetFieldConstraint:
    raw = data.get(key)
    if not isinstance(raw, dict):
        raise ValidationError(f"fleet ship record fields {key} must be an object")
    return fleet_field_constraint_from_json(raw)


def fleet_retirement_outcome_to_json(outcome: FleetRetirementOutcome) -> dict[str, Any]:
    payload: dict[str, Any] = {"kind": outcome.disposition}
    if isinstance(outcome, FleetRetiredTraded):
        payload["counterpartyPlayerId"] = outcome.counterparty_player_id
    return payload


def fleet_retirement_outcome_from_json(data: dict[str, Any]) -> FleetRetirementOutcome:
    kind = data.get("kind")
    if kind == FleetRetiredTraded.disposition:
        return FleetRetiredTraded(
            counterparty_player_id=_require_int(
                data.get("counterpartyPlayerId"),
                field_name="fleet retirement traded counterpartyPlayerId",
            )
        )
    if kind == FleetRetiredLost.disposition:
        if "counterpartyPlayerId" in data:
            raise ValidationError("fleet retirement lost must not carry counterpartyPlayerId")
        return FleetRetiredLost()
    raise ValidationError(f"unknown fleet retirement kind: {kind!r}")


def fleet_retirement_to_json(retirement: FleetRetirement) -> dict[str, Any]:
    return {
        **fleet_retirement_outcome_to_json(retirement.outcome),
        "turn": retirement.turn,
        "source": retirement.source,
        "shipClass": retirement.ship_class,
        "chargedDepartureTurn": retirement.charged_departure_turn,
    }


def fleet_retirement_from_json(data: dict[str, Any]) -> FleetRetirement:
    source = data.get("source")
    if source not in get_args(FleetRetirementSource):
        raise ValidationError(f"fleet retirement source is invalid: {source!r}")
    ship_class = data.get("shipClass")
    if ship_class not in get_args(FleetShipClass):
        raise ValidationError(f"fleet retirement shipClass is invalid: {ship_class!r}")
    charged_departure_turn = data.get("chargedDepartureTurn")
    return FleetRetirement(
        outcome=fleet_retirement_outcome_from_json(data),
        turn=_require_int(data.get("turn"), field_name="fleet retirement turn"),
        source=source,
        ship_class=ship_class,
        charged_departure_turn=(
            None
            if charged_departure_turn is None
            else _require_int(
                charged_departure_turn,
                field_name="fleet retirement chargedDepartureTurn",
            )
        ),
    )


def fleet_ship_record_to_json(record: FleetShipRecord) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "recordId": record.record_id,
        "disposition": record.disposition,
        "qualifiers": fleet_row_qualifiers_to_json(record.qualifiers),
        "fields": fleet_ship_record_fields_to_json(record.fields),
        "buildOptionSets": [
            fleet_build_option_set_to_json(option_set) for option_set in record.build_option_sets
        ],
        "events": [fleet_evidence_event_to_json(event) for event in record.events],
    }
    if record.display_default_option_set_index is not None:
        payload["displayDefaultOptionSetIndex"] = record.display_default_option_set_index
    if record.last_seen is not None:
        payload["lastSeen"] = fleet_last_seen_to_json(record.last_seen)
    if record.retirement is not None:
        payload["retirement"] = fleet_retirement_to_json(record.retirement)
    return payload


def fleet_ship_record_from_json(data: dict[str, Any]) -> FleetShipRecord:
    record_id = data.get("recordId")
    disposition = data.get("disposition", "active")
    if not isinstance(record_id, str):
        raise ValidationError("fleet ship record recordId must be a string")
    if disposition not in FLEET_SHIP_DISPOSITIONS:
        raise ValidationError("fleet ship record disposition is invalid")

    qualifiers_raw = data.get("qualifiers", {})
    if not isinstance(qualifiers_raw, dict):
        raise ValidationError("fleet ship record qualifiers must be an object")

    fields_raw = data.get("fields")
    if not isinstance(fields_raw, dict):
        raise ValidationError("fleet ship record fields must be an object")

    build_option_sets = [
        fleet_build_option_set_from_json(option_set)
        for option_set in _require_object_list(
            data.get("buildOptionSets", []),
            field_name="fleet ship record buildOptionSets",
        )
    ]

    events = [
        fleet_evidence_event_from_json(event)
        for event in _require_object_list(
            data.get("events", []),
            field_name="fleet ship record events",
        )
    ]

    display_default_option_set_index = data.get("displayDefaultOptionSetIndex")
    if display_default_option_set_index is not None and (
        not isinstance(display_default_option_set_index, int)
        or isinstance(display_default_option_set_index, bool)
    ):
        raise ValidationError("fleet ship record displayDefaultOptionSetIndex must be an int")
    if display_default_option_set_index is not None:
        if not build_option_sets:
            raise ValidationError(
                "fleet ship record displayDefaultOptionSetIndex requires buildOptionSets"
            )
        if not 0 <= display_default_option_set_index < len(build_option_sets):
            raise ValidationError("fleet ship record displayDefaultOptionSetIndex is out of range")

    last_seen_raw = data.get("lastSeen")
    last_seen: FleetLastSeen | None = None
    if last_seen_raw is not None:
        if not isinstance(last_seen_raw, dict):
            raise ValidationError("fleet ship record lastSeen must be an object")
        last_seen = fleet_last_seen_from_json(last_seen_raw)

    retirement_raw = data.get("retirement")
    retirement: FleetRetirement | None = None
    if retirement_raw is not None:
        if not isinstance(retirement_raw, dict):
            raise ValidationError("fleet ship record retirement must be an object")
        retirement = fleet_retirement_from_json(retirement_raw)

    return FleetShipRecord(
        record_id=record_id,
        disposition=disposition,
        qualifiers=fleet_row_qualifiers_from_json(qualifiers_raw),
        fields=fleet_ship_record_fields_from_json(fields_raw),
        build_option_sets=build_option_sets,
        display_default_option_set_index=display_default_option_set_index,
        last_seen=last_seen,
        events=events,
        retirement=retirement,
    )


def fleet_count_discrepancy_to_json(discrepancy: FleetCountDiscrepancy) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "hostTurn": discrepancy.host_turn,
        "activeRowCount": discrepancy.active_row_count,
        "scoreboardImpliedCount": discrepancy.scoreboard_implied_count,
    }
    if discrepancy.report_refs:
        payload["reportRefs"] = list(discrepancy.report_refs)
    return payload


def fleet_count_discrepancy_from_json(data: dict[str, Any]) -> FleetCountDiscrepancy:
    host_turn = data.get("hostTurn")
    active_row_count = data.get("activeRowCount")
    scoreboard_implied_count = data.get("scoreboardImpliedCount")
    if not isinstance(host_turn, int) or isinstance(host_turn, bool):
        raise ValidationError("fleet count discrepancy hostTurn must be an int")
    if not isinstance(active_row_count, int) or isinstance(active_row_count, bool):
        raise ValidationError("fleet count discrepancy activeRowCount must be an int")
    if not isinstance(scoreboard_implied_count, int) or isinstance(scoreboard_implied_count, bool):
        raise ValidationError("fleet count discrepancy scoreboardImpliedCount must be an int")

    report_refs_raw = data.get("reportRefs", [])
    if not isinstance(report_refs_raw, list):
        raise ValidationError("fleet count discrepancy reportRefs must be a list")
    report_refs: list[str] = []
    for report_ref in report_refs_raw:
        if not isinstance(report_ref, str):
            raise ValidationError("fleet count discrepancy reportRefs entries must be strings")
        report_refs.append(report_ref)

    return FleetCountDiscrepancy(
        host_turn=host_turn,
        active_row_count=active_row_count,
        scoreboard_implied_count=scoreboard_implied_count,
        report_refs=tuple(report_refs),
    )


def fleet_scoreboard_departure_to_json(departure: FleetScoreboardDeparture) -> dict[str, Any]:
    return {
        "scoreboardTurn": departure.scoreboard_turn,
        "warships": departure.warships,
        "freighters": departure.freighters,
    }


def fleet_scoreboard_departure_from_json(data: dict[str, Any]) -> FleetScoreboardDeparture:
    departure = FleetScoreboardDeparture(
        scoreboard_turn=_require_int(
            data.get("scoreboardTurn"),
            field_name="fleet scoreboard departure scoreboardTurn",
        ),
        warships=_require_int(
            data.get("warships"),
            field_name="fleet scoreboard departure warships",
        ),
        freighters=_require_int(
            data.get("freighters"),
            field_name="fleet scoreboard departure freighters",
        ),
    )
    if departure.warships < 0 or departure.freighters < 0:
        raise ValidationError("fleet scoreboard departure counts must be non-negative")
    if departure.warships == 0 and departure.freighters == 0:
        raise ValidationError("fleet scoreboard departure must record at least one drop")
    return departure


def fleet_acquisition_ledger_to_json(ledger: FleetAcquisitionLedger) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "playerId": ledger.player_id,
        "playerName": ledger.player_name,
        "records": [fleet_ship_record_to_json(record) for record in ledger.records],
        "scoreboardDepartures": [
            fleet_scoreboard_departure_to_json(departure)
            for departure in ledger.scoreboard_departures
        ],
    }
    if ledger.discrepancy is not None:
        payload["discrepancy"] = fleet_count_discrepancy_to_json(ledger.discrepancy)
    return payload


def _ledger_player_id_from_json(data: dict[str, Any]) -> int:
    player_id = data.get("playerId")
    if not isinstance(player_id, int) or isinstance(player_id, bool):
        raise ValidationError("fleet acquisition ledger playerId must be an int")
    return player_id


def fleet_acquisition_ledger_from_json(data: dict[str, Any]) -> FleetAcquisitionLedger:
    player_id = _ledger_player_id_from_json(data)

    player_name = data.get("playerName", "")
    if not isinstance(player_name, str):
        raise ValidationError("fleet acquisition ledger playerName must be a string")

    discrepancy_raw = data.get("discrepancy")
    discrepancy: FleetCountDiscrepancy | None = None
    if discrepancy_raw is not None:
        if not isinstance(discrepancy_raw, dict):
            raise ValidationError("fleet acquisition ledger discrepancy must be an object")
        discrepancy = fleet_count_discrepancy_from_json(discrepancy_raw)

    return FleetAcquisitionLedger(
        player_id=player_id,
        player_name=player_name,
        records=[
            fleet_ship_record_from_json(record)
            for record in _require_object_list(
                data.get("records", []),
                field_name="fleet acquisition ledger records",
            )
        ],
        discrepancy=discrepancy,
        scoreboard_departures=[
            fleet_scoreboard_departure_from_json(departure)
            for departure in _require_object_list(
                data.get("scoreboardDepartures", []),
                field_name="fleet acquisition ledger scoreboardDepartures",
            )
        ],
    )


def _fleet_ledgers_in_roster_order(
    ledgers: list[FleetAcquisitionLedger],
    turn: TurnInfo,
) -> list[FleetAcquisitionLedger]:
    """Order ledgers by turn roster (perspective first), not player-id storage order."""
    rank = {player.id: index for index, player in enumerate(iter_turn_players(turn))}
    fallback = len(rank)
    return sorted(
        ledgers,
        key=lambda ledger: (rank.get(ledger.player_id, fallback), ledger.player_id),
    )


def _fleet_turn_snapshot_players_to_json(
    snapshot: FleetTurnSnapshot,
    turn: TurnInfo,
) -> list[dict[str, Any]]:
    ordered = _fleet_ledgers_in_roster_order(snapshot.players, turn)
    return [fleet_acquisition_ledger_to_json(player_ledger) for player_ledger in ordered]


def fleet_materialization_provenance_from_json(
    data: dict[str, Any],
) -> FleetMaterializationProvenance:
    turn_evidence_at_n = data.get("turnEvidenceAtN", False)
    prior_ledger_at_n_minus_1 = data.get("priorLedgerAtNMinus1", False)
    eliminated_at_turn = data.get("eliminatedAtTurn", False)
    if not isinstance(turn_evidence_at_n, bool):
        raise ValidationError("fleet materialization provenance turnEvidenceAtN must be a bool")
    if not isinstance(prior_ledger_at_n_minus_1, bool):
        raise ValidationError(
            "fleet materialization provenance priorLedgerAtNMinus1 must be a bool",
        )
    if not isinstance(eliminated_at_turn, bool):
        raise ValidationError(
            "fleet materialization provenance eliminatedAtTurn must be a bool",
        )
    return FleetMaterializationProvenance(
        turn_evidence_at_n=turn_evidence_at_n,
        prior_ledger_at_n_minus_1=prior_ledger_at_n_minus_1,
        eliminated_at_turn=eliminated_at_turn,
    )


def fleet_materialization_provenance_to_json(
    provenance: FleetMaterializationProvenance,
) -> dict[str, bool]:
    return {
        "turnEvidenceAtN": provenance.turn_evidence_at_n,
        "priorLedgerAtNMinus1": provenance.prior_ledger_at_n_minus_1,
        "eliminatedAtTurn": provenance.eliminated_at_turn,
    }


# The stored fields ``persisted_ledger_metadata_from_json`` reads.
PERSISTED_LEDGER_METADATA_FIELDS = ("materializationVersion", "provenance", "evidenceGeneration")


def persisted_ledger_metadata_from_json(data: dict[str, Any]) -> PersistedLedgerMetadata:
    """Decode a stored ledger's metadata. ``data`` need not carry the ledger."""
    provenance_wire = data.get("provenance", {})
    if not isinstance(provenance_wire, dict):
        raise ValidationError("persisted fleet ledger provenance must be an object")
    return PersistedLedgerMetadata(
        provenance=fleet_materialization_provenance_from_json(provenance_wire),
        materialization_version=fleet_materialization_version_from_json(data),
        evidence_generation=fleet_evidence_generation_from_json(data),
    )


def _persisted_ledger_body(data: dict[str, Any]) -> dict[str, Any]:
    ledger_wire = data.get("ledger")
    if not isinstance(ledger_wire, dict):
        raise ValidationError("persisted fleet ledger ledger must be an object")
    return ledger_wire


def persisted_ledger_player_id_from_json(data: dict[str, Any]) -> int:
    """The player a persisted ledger belongs to, without decoding its records."""
    return _ledger_player_id_from_json(_persisted_ledger_body(data))


def persisted_fleet_ledger_from_json(data: dict[str, Any]) -> PersistedFleetLedger:
    ledger = fleet_acquisition_ledger_from_json(_persisted_ledger_body(data))
    metadata = persisted_ledger_metadata_from_json(data)
    return PersistedFleetLedger(
        ledger=ledger,
        provenance=metadata.provenance,
        materialization_version=metadata.materialization_version,
        evidence_generation=metadata.evidence_generation,
    )


def persisted_fleet_ledger_to_json(persisted: PersistedFleetLedger) -> dict[str, Any]:
    return {
        "ledger": fleet_acquisition_ledger_to_json(persisted.ledger),
        "provenance": fleet_materialization_provenance_to_json(persisted.provenance),
        "materializationVersion": persisted.materialization_version,
        "evidenceGeneration": persisted.evidence_generation,
    }


def fleet_evidence_generation_from_json(data: dict[str, Any]) -> int:
    """Return stored evidence generation, or 0 when the ledger predates the mark."""
    raw = data.get("evidenceGeneration", 0)
    if not isinstance(raw, int) or isinstance(raw, bool):
        return 0
    return raw


def fleet_evidence_mark_from_json(data: dict[str, Any]) -> FleetEvidenceMark:
    generation = data.get("evidenceGeneration", 0)
    if not isinstance(generation, int) or isinstance(generation, bool):
        raise ValidationError("fleet evidence mark evidenceGeneration must be an int")
    applies_raw = data.get("appliesFromTurn")
    applies_from_turn: int | None
    if applies_raw is None:
        applies_from_turn = None
    elif isinstance(applies_raw, int) and not isinstance(applies_raw, bool):
        applies_from_turn = applies_raw
    else:
        raise ValidationError("fleet evidence mark appliesFromTurn must be an int")
    return FleetEvidenceMark(
        evidence_generation=generation,
        applies_from_turn=applies_from_turn,
    )


def fleet_evidence_mark_to_json(mark: FleetEvidenceMark) -> dict[str, Any]:
    payload: dict[str, Any] = {"evidenceGeneration": mark.evidence_generation}
    if mark.applies_from_turn is not None:
        payload["appliesFromTurn"] = mark.applies_from_turn
    return payload


def fleet_turn_snapshot_to_compute_wire(
    snapshot: FleetTurnSnapshot,
    turn: TurnInfo,
) -> dict[str, Any]:
    """Turn-analytic compute response shape (analytic id + per-player ledgers).

    Players follow turn-roster order. Callers need not pre-sort the snapshot.
    """
    return {
        "analyticId": snapshot.analytic_id,
        "players": _fleet_turn_snapshot_players_to_json(snapshot, turn),
    }


def fleet_materialization_version_from_json(data: dict[str, Any]) -> int:
    """Return stored materialization version, or 0 when absent (legacy / unstamped)."""
    raw = data.get("materializationVersion", 0)
    if not isinstance(raw, int) or isinstance(raw, bool):
        return 0
    return raw


# The fleet orchestrator result-wire field holding the stored ledger's JSON.
PERSISTED_LEDGER_WIRE_FIELD = "persistedLedgerWire"
# The result-wire field holding that stored ledger's evidence gaps.
PERSISTED_LEDGER_EVIDENCE_GAPS_WIRE_FIELD = "persistedLedgerEvidenceGaps"


def persisted_ledger_paint_to_result_wire(paint: PersistedLedgerPaint) -> dict[str, object]:
    """Result-wire fields for a stored ledger and its evidence gaps.

    Every fleet persist that stores a ledger, and the policy's satisfied wire,
    writes both fields, so an outcome listener paints the gaps without reading
    the evidence mark.
    """
    return {
        PERSISTED_LEDGER_WIRE_FIELD: persisted_fleet_ledger_to_json(paint.stored),
        PERSISTED_LEDGER_EVIDENCE_GAPS_WIRE_FIELD: evidence_gaps_to_wire(paint.evidence_gaps),
    }


def persisted_ledger_paint_from_result_wire(
    result_wire: object | None,
) -> PersistedLedgerPaint | None:
    """The stored ledger and its gaps on one fleet result wire, or None when it has no ledger.

    A wire that carries the ledger without its gaps is invalid.
    """
    if not isinstance(result_wire, dict):
        return None
    persisted_wire = result_wire.get(PERSISTED_LEDGER_WIRE_FIELD)
    if not isinstance(persisted_wire, dict):
        return None
    if PERSISTED_LEDGER_EVIDENCE_GAPS_WIRE_FIELD not in result_wire:
        raise ValidationError(
            f"fleet result wire {PERSISTED_LEDGER_WIRE_FIELD} has no "
            f"{PERSISTED_LEDGER_EVIDENCE_GAPS_WIRE_FIELD}"
        )
    return PersistedLedgerPaint(
        stored=persisted_fleet_ledger_from_json(persisted_wire),
        evidence_gaps=evidence_gaps_from_wire(
            result_wire[PERSISTED_LEDGER_EVIDENCE_GAPS_WIRE_FIELD]
        ),
    )


def _persisted_ledger_wire_with(result_wire: object | None, field: str) -> dict[str, Any] | None:
    """The ``persistedLedgerWire`` of one fleet orchestrator result wire, when it has ``field``."""
    if not isinstance(result_wire, dict):
        return None
    persisted_wire = result_wire.get(PERSISTED_LEDGER_WIRE_FIELD)
    if not isinstance(persisted_wire, dict) or field not in persisted_wire:
        return None
    return persisted_wire


def materialization_version_from_fleet_compute_result_wire(
    result_wire: object | None,
) -> int | None:
    """Read materialization version from one fleet orchestrator result wire."""
    persisted_wire = _persisted_ledger_wire_with(result_wire, "materializationVersion")
    if persisted_wire is None:
        return None
    return fleet_materialization_version_from_json(persisted_wire)


def evidence_generation_from_fleet_compute_result_wire(
    result_wire: object | None,
) -> int | None:
    """Read the stored ledger's evidence generation from one fleet orchestrator result wire."""
    persisted_wire = _persisted_ledger_wire_with(result_wire, "evidenceGeneration")
    if persisted_wire is None:
        return None
    return fleet_evidence_generation_from_json(persisted_wire)


def is_current_fleet_materialization_version(version: int) -> bool:
    return version == FLEET_MATERIALIZATION_VERSION
