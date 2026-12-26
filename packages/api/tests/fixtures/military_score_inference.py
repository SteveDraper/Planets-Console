"""Shared fixtures and helpers for military score inference tests."""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from api.analytics.fleet.types import FleetShipRecord
from api.analytics.military_score_inference.fleet_torp_overlay import FleetTorpOverlay
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceObservation,
    InferenceResult,
)
from api.analytics.military_score_inference.policy_ladder import solve_with_policy_ladder
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.recorded_arrivals import (
    DonorRecordValues,
    RecordedArrivals,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    ACQUIRED_SHIP_ACTION_PREFIX,
)
from api.analytics.military_score_inference.uncharacterized_roster import (
    STATUS_UNCHARACTERIZED_ROSTER,
)
from api.concepts.scoreboard_deltas import ScoreboardDeltaSource
from api.models.components import Beam, Engine, Hull, Torpedo
from api.models.game import TurnInfo
from api.models.player import Score
from api.models.ship import Ship
from api.serialization.turn import turn_info_from_json

ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "api" / "storage" / "assets"


def legacy_fleet_torp_overlay() -> FleetTorpOverlay:
    """Return a disabled fleet torp overlay for pre-#87 catalog behavior.

    Tier-policy and legacy-admission tests pass this explicitly so they opt out of
    the production default empty-belief overlay while still exercising ladder
    steps that admit torpedoes without fleet-informed beliefs.
    """
    return FleetTorpOverlay.disabled()


def prior_fleet_without_max_tech(
    *records: FleetShipRecord,
    overlay: FleetTorpOverlay | None = None,
) -> PriorTurnFleetTorpResolution:
    """A prior fleet that gives a solve these records and overlay but no max tech.

    The status is ``pending`` because an applied fleet also applies max tech, and
    the sample catalogs are small enough that this skips the early tiers.
    """
    return PriorTurnFleetTorpResolution(overlay=overlay, input_status="pending", records=records)


def refused_ladder_result(
    observation: InferenceObservation,
    turn: TurnInfo,
    *records: FleetShipRecord,
) -> InferenceResult:
    """The case-2 result of a row whose policy ladder refuses military SAT."""
    result, *_ = solve_with_policy_ladder(
        observation, turn, prior_fleet=prior_fleet_without_max_tech(*records)
    )
    assert result.status == STATUS_UNCHARACTERIZED_ROSTER
    return result


def _observation(
    *,
    military_delta_2x: int = 1100,
    warship_delta: int = 1,
    freighter_delta: int = 0,
    priority_point_delta: int | None = None,
    starbases_owned: int = 3,
    military_partition_slack_2x: int = 0,
    planet_delta: int = 0,
    starbase_delta: int = 0,
) -> InferenceObservation:
    """Player 8's row. By default its idle-dock PP implies just the builds its columns show."""
    if priority_point_delta is None:
        visible_builds = max(0, warship_delta) + max(0, freighter_delta)
        priority_point_delta = 2 * max(0, starbases_owned - visible_builds)
    return InferenceObservation(
        player_id=8,
        turn=111,
        military_delta_2x=military_delta_2x,
        warship_delta=warship_delta,
        freighter_delta=freighter_delta,
        priority_point_delta=priority_point_delta,
        starbases_owned=starbases_owned,
        is_after_ship_limit=False,
        military_partition_slack_2x=military_partition_slack_2x,
        planet_delta=planet_delta,
        starbase_delta=starbase_delta,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )


def recorded_arrivals(*values: tuple[int, ...]) -> RecordedArrivals:
    """Donor records ``r0``, ``r1`` and so on, each with these military values."""
    return _records_with_values({f"r{index}": record for index, record in enumerate(values)})


def _records_with_values(values_by_record: Mapping[str, tuple[int, ...]]) -> RecordedArrivals:
    return RecordedArrivals(
        records=tuple(
            DonorRecordValues(record_id=record_id, values_2x=values)
            for record_id, values in values_by_record.items()
        )
    )


def recorded_warship_arrival(
    player_id: int, **values_by_record: tuple[int, ...]
) -> CandidateAction:
    """An arrival from one donor that can be any of these records, up to all of them."""
    return _warship_arrival(
        player_id,
        upper_bound=len(values_by_record),
        recorded_arrivals=_records_with_values(values_by_record),
    )


def interval_warship_arrival(
    player_id: int, *, max_2x: int, upper_bound: int = 1
) -> CandidateAction:
    """An arrival from one donor whose ship can have any value from 0 to ``max_2x``."""
    return _warship_arrival(
        player_id, upper_bound=upper_bound, score_delta_2x_min=0, score_delta_2x_max=max_2x
    )


def _warship_arrival(player_id: int, **fields: object) -> CandidateAction:
    return CandidateAction(
        id=f"{ACQUIRED_SHIP_ACTION_PREFIX}warship:from:{player_id}",
        label=f"Acquired warship from player {player_id}",
        score_delta_2x=0,
        warship_delta=1,
        counterparty_player_id=player_id,
        **fields,
    )


def without_player_minefields(turn: TurnInfo, player_id: int) -> TurnInfo:
    """Drop viewpoint-RST owner fields so tests stay out of the ship-first overlay."""
    return replace(
        turn,
        minefields=tuple(field for field in turn.minefields if field.ownerid != player_id),
    )


def with_score_owners_in_roster(turn: TurnInfo) -> TurnInfo:
    """Add a roster entry for every score owner the trimmed sample roster lacks."""
    roster_ids = {player.id for player in turn.players}
    missing_owner_ids = sorted({score.ownerid for score in turn.scores} - roster_ids)
    template = turn.players[0]
    return replace(
        turn,
        players=(
            *turn.players,
            *(replace(template, id=owner_id) for owner_id in missing_owner_ids),
        ),
    )


def score_with_cleared_columns(template: Score, **fields) -> Score:
    """Copy a sample score with point columns zeroed, then apply ``fields``."""
    return replace(
        template,
        prioritypoints=0,
        prioritypointchange=0,
        inventoryscore=0,
        inventorychange=0,
        percent=0.0,
        percentchange=0.0,
        victoryscore=0,
        victoryscorechange=0,
        **fields,
    )


def turn_with_scoreboard(
    sample_turn: TurnInfo,
    *,
    turn_number: int,
    acceleratedturns: int,
    scores: Iterable[Score],
    homeworld_has_starbase: bool = True,
    ships: Sequence[Ship] | None = None,
) -> TurnInfo:
    """Settings, scores, and roster owners for an opening-scoreboard test turn.

    Pass ``ships`` to replace the sample ship list. Omit it to keep that list.
    """
    updated = replace(
        sample_turn,
        settings=replace(
            sample_turn.settings,
            turn=turn_number,
            acceleratedturns=acceleratedturns,
            homeworldhasstarbase=homeworld_has_starbase,
        ),
        scores=tuple(scores),
    )
    if ships is not None:
        updated = replace(updated, ships=ships)
    return with_score_owners_in_roster(updated)


@pytest.fixture
def sample_turn():
    with open(ASSETS_DIR / "turn_sample.json") as handle:
        return turn_info_from_json(json.load(handle))


@pytest.fixture
def first_turn(sample_turn):
    return replace(
        sample_turn,
        settings=replace(sample_turn.settings, turn=1),
    )


@pytest.fixture
def synthetic_catalog_context():
    from tests.fixtures.military_score_inference_prior_weights import minimal_prior_catalog

    freighter = Hull(
        id=15,
        name="Small Deep Space Freighter",
        tritanium=2,
        duranium=2,
        molybdenum=3,
        fueltank=100,
        crew=10,
        engines=1,
        mass=10,
        techlevel=1,
        cargo=70,
        fighterbays=0,
        launchers=0,
        beams=0,
        cancloak=False,
        cost=10,
        special="",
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
    warship = Hull(
        id=24,
        name="Serpent Class Escort",
        tritanium=33,
        duranium=15,
        molybdenum=5,
        fueltank=160,
        crew=35,
        engines=1,
        mass=55,
        techlevel=1,
        cargo=20,
        fighterbays=0,
        launchers=0,
        beams=2,
        cancloak=False,
        cost=40,
        special="",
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
    carrier = Hull(
        id=71,
        name="Carrier",
        tritanium=10,
        duranium=10,
        molybdenum=10,
        fueltank=200,
        crew=100,
        engines=2,
        mass=100,
        techlevel=5,
        cargo=50,
        fighterbays=5,
        launchers=0,
        beams=0,
        cancloak=False,
        cost=100,
        special="",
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
    engine = Engine(
        id=1,
        name="Stardrive 1",
        cost=5,
        tritanium=1,
        duranium=1,
        molybdenum=1,
        techlevel=1,
        warp1=50,
        warp2=40,
        warp3=30,
        warp4=20,
        warp5=10,
        warp6=0,
        warp7=0,
        warp8=0,
        warp9=0,
    )
    beam = Beam(
        id=1,
        name="Laser",
        cost=1,
        tritanium=1,
        duranium=0,
        molybdenum=0,
        mass=1,
        techlevel=1,
        crewkill=10,
        damage=3,
    )
    torpedo = Torpedo(
        id=1,
        fullid=1,
        name="Mark 1 Photon",
        torpedocost=1,
        launchercost=1,
        tritanium=1,
        duranium=1,
        molybdenum=0,
        mass=1,
        techlevel=1,
        crewkill=10,
        damage=5,
        combatrange=3,
    )
    return {
        "hulls_by_id": {freighter.id: freighter, warship.id: warship, carrier.id: carrier},
        "engines_by_id": {engine.id: engine},
        "beams_by_id": {beam.id: beam},
        "torpedos_by_id": {torpedo.id: torpedo},
        "buildable_hull_ids": frozenset({freighter.id, warship.id, carrier.id}),
        "eligible_engine_ids": frozenset({engine.id}),
        "eligible_beam_ids": frozenset({beam.id}),
        "eligible_torp_ids": frozenset({torpedo.id}),
        "prior_catalog": minimal_prior_catalog(),
    }


@pytest.fixture
def synthetic_catalog_build_context(synthetic_catalog_context):
    return synthetic_catalog_context
