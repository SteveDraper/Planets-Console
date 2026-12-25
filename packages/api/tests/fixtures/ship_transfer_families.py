"""Shared record builders and catalog helpers for ship transfer family tests (#370)."""

from dataclasses import replace

from api.analytics.fleet.types import (
    FleetBuildOptionSet,
    FleetEvidenceEvent,
    FleetFieldKnown,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.analytics.military_score_inference.models import InferenceObservation
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PublicScoreboardRow,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    ShipTransferCatalogFragment,
    build_ship_transfer_catalog_fragment,
)
from api.concepts.hulls import UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID
from api.concepts.ship_build_military import ship_build_military_score_delta_2x
from api.concepts.turn_component_catalog import turn_component_indexes
from api.models.game import TurnInfo
from api.models.ship import Ship
from tests.fixtures.military_score_inference import _observation


def _scoreboard_class_event(ship_class: str) -> FleetEvidenceEvent:
    return FleetEvidenceEvent(
        event_id=f"delta-{ship_class}",
        kind="scoreboard_delta",
        turn=110,
        source="scoreboard",
        payload={"shipClass": ship_class},
    )


def _known_warship_record(
    synthetic_catalog_context,
    *,
    beam_count: int = 2,
    record_id: str = "known-serpent",
) -> tuple[FleetShipRecord, int]:
    hull = synthetic_catalog_context["hulls_by_id"][24]
    engine = synthetic_catalog_context["engines_by_id"][1]
    beam = synthetic_catalog_context["beams_by_id"][1]
    military_2x = ship_build_military_score_delta_2x(
        hull,
        engine,
        beam,
        None,
        beam_count=beam_count,
        launcher_count=0,
    )
    record = known_spec_warship_record(record_id, hull_id=24, beam_count=beam_count)
    return record, military_2x


def known_spec_warship_record(record_id: str, *, hull_id: int, beam_count: int) -> FleetShipRecord:
    """A warship with known hull, engine 1, beam 1 and mount counts, so it has a military price."""
    return FleetShipRecord(
        record_id=record_id,
        fields=FleetShipRecordFields(
            hull=FleetFieldKnown(hull_id),
            engine=FleetFieldKnown(1),
            beams=FleetFieldKnown(1),
            launchers=FleetFieldKnown(0),
        ),
        build_option_sets=[
            FleetBuildOptionSet(
                hull_id=hull_id,
                engine_id=1,
                beam_id=1,
                beam_count=beam_count,
                launcher_count=0,
            )
        ],
    )


def known_spec_warship_military_2x(turn: TurnInfo, *, hull_id: int, beam_count: int) -> int:
    """What a ``known_spec_warship_record`` ship is worth with the components of ``turn``."""
    components = turn_component_indexes(turn)
    return ship_build_military_score_delta_2x(
        components.hulls_by_id[hull_id],
        components.engines_by_id[1],
        components.beams_by_id[1],
        None,
        beam_count=beam_count,
        launcher_count=0,
    )


def known_spec_freighter_record(record_id: str) -> FleetShipRecord:
    """A Large Deep Space Freighter with known hull, engine and empty mounts."""
    return FleetShipRecord(
        record_id=record_id,
        fields=FleetShipRecordFields(
            hull=FleetFieldKnown(16),
            engine=FleetFieldKnown(1),
            beams=FleetFieldKnown(0),
            launchers=FleetFieldKnown(0),
        ),
        events=[_scoreboard_class_event("freighter")],
    )


def _envelope_warship_record() -> FleetShipRecord:
    return FleetShipRecord(
        record_id="envelope-warship",
        events=[_scoreboard_class_event("warship")],
        build_option_sets=[
            FleetBuildOptionSet(
                military_score_delta_2x_min=20,
                military_score_delta_2x_max=80,
            )
        ],
    )


def _class_only_warship_record() -> FleetShipRecord:
    return FleetShipRecord(
        record_id="class-only-warship",
        events=[_scoreboard_class_event("warship")],
    )


def _singleton_unknown_hull_warship() -> FleetShipRecord:
    """Scoreboard warship, unknown fields, one precise option set (no envelopes)."""
    record = _class_only_warship_record()
    record.record_id = "singleton-unknown"
    record.build_option_sets = [
        FleetBuildOptionSet(
            combo_id="combo_24_1_1_none_2_0",
            hull_id=24,
            engine_id=1,
            beam_id=1,
            beam_count=2,
            launcher_count=0,
        )
    ]
    return record


def _multi_hull_unknown_warship() -> FleetShipRecord:
    """Same class-only shape with two hulls and no military envelopes."""
    record = _class_only_warship_record()
    record.record_id = "fan-unknown"
    record.build_option_sets = [
        FleetBuildOptionSet(
            hull_id=24,
            engine_id=1,
            beam_id=1,
            beam_count=2,
            launcher_count=0,
        ),
        FleetBuildOptionSet(
            hull_id=71,
            engine_id=1,
            beam_count=0,
            launcher_count=0,
        ),
    ]
    return record


def _enveloped_multi_hull_unknown_warship() -> FleetShipRecord:
    """Multi-hull fan that unique-fill cannot pin, but envelopes still admit."""
    record = _multi_hull_unknown_warship()
    record.record_id = "fan-unknown-enveloped"
    record.build_option_sets = [
        FleetBuildOptionSet(
            hull_id=24,
            engine_id=1,
            beam_id=1,
            beam_count=2,
            launcher_count=0,
            military_score_delta_2x_min=20,
            military_score_delta_2x_max=80,
        ),
        FleetBuildOptionSet(
            hull_id=71,
            engine_id=1,
            beam_count=0,
            launcher_count=0,
            military_score_delta_2x_min=20,
            military_score_delta_2x_max=80,
        ),
    ]
    return record


def _unknown_hull_envelope_warship_record() -> FleetShipRecord:
    return FleetShipRecord(
        record_id="unknown-hull-envelope",
        events=[_scoreboard_class_event("warship")],
        build_option_sets=[
            FleetBuildOptionSet(
                hull_id=UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID,
                military_score_delta_2x_min=20,
                military_score_delta_2x_max=80,
            )
        ],
    )


def _class_only_freighter_record() -> FleetShipRecord:
    return FleetShipRecord(
        record_id="class-only-freighter",
        events=[_scoreboard_class_event("freighter")],
    )


def _viewpoint_ship(*, ship_id: int, ownerid: int = 8, hullid: int = 24) -> Ship:
    return Ship(
        id=ship_id,
        friendlycode="aaa",
        name=f"S{ship_id}",
        warp=0,
        x=0,
        y=0,
        beams=0,
        bays=0,
        torps=0,
        mission=0,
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
        targetx=0,
        targety=0,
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


def _peer_row(
    player_id: int,
    *,
    warship: int,
    military_2x: int,
    freighter: int = 0,
) -> PublicScoreboardRow:
    return PublicScoreboardRow(
        player_id=player_id,
        warship_delta=warship,
        freighter_delta=freighter,
        military_delta_2x=military_2x,
    )


def idle_dock_balanced_warship_build_observation(
    *,
    military_delta_2x: int,
) -> InferenceObservation:
    """1 SB, PP 0, +1 warship: idle-dock k equals net, so no arrival is forced."""
    return _observation(
        military_delta_2x=military_delta_2x,
        warship_delta=1,
        starbases_owned=1,
    )


def _transfer_catalog_kwargs(synthetic_catalog_context) -> dict:
    return {
        "hulls_by_id": synthetic_catalog_context["hulls_by_id"],
        "engines_by_id": synthetic_catalog_context["engines_by_id"],
        "beams_by_id": synthetic_catalog_context["beams_by_id"],
        "torpedos_by_id": synthetic_catalog_context["torpedos_by_id"],
    }


def _transfer_fragment_kwargs(
    synthetic_catalog_context, *, this_turn_ships: tuple[Ship, ...] = ()
) -> dict:
    """Component inputs of the fragment builder. By default no ship is visible this turn."""
    return {
        **_transfer_catalog_kwargs(synthetic_catalog_context),
        "buildable_hull_ids": synthetic_catalog_context["buildable_hull_ids"],
        "this_turn_ships": this_turn_ships,
    }


def _class_flip_trade_catalog(
    synthetic_catalog_context,
    *,
    first_beam_count: int = 1,
    matching_beam_count: int = 2,
) -> tuple[InferenceObservation, ShipTransferCatalogFragment, int, int]:
    first, first_military = _known_warship_record(
        synthetic_catalog_context,
        beam_count=first_beam_count,
        record_id="serpent-first",
    )
    matching, matching_military = _known_warship_record(
        synthetic_catalog_context,
        beam_count=matching_beam_count,
        record_id="serpent-matching",
    )
    assert first_military != matching_military
    observation = replace(
        _observation(
            military_delta_2x=-matching_military,
            warship_delta=-1,
            freighter_delta=1,
        ),
        priority_point_delta=1,
    )
    fragment = build_ship_transfer_catalog_fragment(
        observation,
        peer_rows=(_peer_row(3, warship=1, freighter=-1, military_2x=matching_military),),
        prior_fleet_records=(first, matching),
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    return observation, fragment, first_military, matching_military


def _same_class_swap_catalog(
    synthetic_catalog_context,
    *,
    swap_military_2x: int = 40,
) -> tuple[InferenceObservation, ShipTransferCatalogFragment]:
    first, first_military = _known_warship_record(
        synthetic_catalog_context,
        beam_count=1,
        record_id="serpent-first",
    )
    second, second_military = _known_warship_record(
        synthetic_catalog_context,
        beam_count=2,
        record_id="serpent-second",
    )
    assert first_military != second_military
    observation = _observation(
        military_delta_2x=swap_military_2x,
        warship_delta=0,
        freighter_delta=0,
    )
    fragment = build_ship_transfer_catalog_fragment(
        observation,
        peer_rows=(_peer_row(3, warship=0, military_2x=-swap_military_2x),),
        prior_fleet_records=(first, second),
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    return observation, fragment


def _two_ship_class_flip_trade_fragment(
    synthetic_catalog_context,
    prior_fleet_records: tuple[FleetShipRecord, ...],
    *,
    military_delta_2x: int,
    this_turn_ships: tuple[Ship, ...] = (),
) -> tuple[InferenceObservation, ShipTransferCatalogFragment]:
    observation = replace(
        _observation(
            military_delta_2x=military_delta_2x,
            warship_delta=-2,
            freighter_delta=2,
        ),
        priority_point_delta=1,
    )
    fragment = build_ship_transfer_catalog_fragment(
        observation,
        peer_rows=(_peer_row(3, warship=2, freighter=-2, military_2x=-military_delta_2x),),
        prior_fleet_records=prior_fleet_records,
        **_transfer_fragment_kwargs(synthetic_catalog_context, this_turn_ships=this_turn_ships),
    )
    return observation, fragment
