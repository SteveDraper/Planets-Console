"""Case-2 emit: placeholder departures, unknown-loss leftover, lattice signatures."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetBuildOptionSet,
    FleetFieldKnown,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.analytics.military_score_inference import analytic
from api.analytics.military_score_inference.inference_api_payload import (
    format_inference_summary,
    inference_api_payload,
    product_payload_fields,
)
from api.analytics.military_score_inference.military_sat_admission import (
    resolve_military_sat_admission,
)
from api.analytics.military_score_inference.models import InferenceObservation, InferenceResult
from api.analytics.military_score_inference.policy_ladder import solve_with_policy_ladder
from api.analytics.military_score_inference.post_unsat_placeholders import (
    UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID,
)
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    classify_public_scoreboard_pairing,
    public_scoreboard_row_from_observation,
    transfer_budget_for_row,
)
from api.analytics.military_score_inference.uncharacterized_roster import (
    STATUS_UNCHARACTERIZED_ROSTER,
    emit_uncharacterized_roster,
    uncharacterized_roster_result,
    unknown_loss_bound_2x,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    DepartureReceiver,
    ExactSetDeparturePin,
    ExactSetPinRecord,
    LatticeSignature,
    PlaceholderBuild,
    PlaceholderDeparture,
    PointLeftover,
    UnknownLossBoundLeftover,
)
from api.analytics.scores.export_wire import (
    product_fields_from_persisted_row,
    product_fields_from_wire_complete,
)
from api.concepts.hulls import UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID
from api.concepts.scoreboard_deltas import ScoreboardDeltaSource
from api.concepts.ship_build_military import warship_construction_envelope_2x
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.serialization.uncharacterized_roster import (
    PLACEHOLDER_DEPARTURE_ID,
    UncharacterizedRosterCodecError,
    departure_pins_from_json,
    departure_pins_to_json,
    lattice_signature_from_json,
    lattice_signature_to_json,
    leftover_from_json,
    leftover_to_json,
    placeholder_departure_from_json,
    placeholder_departure_to_json,
)

from tests.fixtures.military_score_inference import (
    _observation,
    prior_fleet_without_max_tech,
    refused_ladder_result,
    without_player_minefields,
)
from tests.fixtures.pp_gap_transfer import birds_row
from tests.fixtures.ship_transfer_families import (
    _class_only_freighter_record,
    _class_only_warship_record,
    _peer_row,
    _scoreboard_class_event,
    _singleton_unknown_hull_warship,
)


def _observation_from_row(row) -> InferenceObservation:
    return InferenceObservation(
        player_id=row.player_id,
        turn=15,
        military_delta_2x=row.military_delta_2x,
        warship_delta=row.warship_delta,
        freighter_delta=row.freighter_delta,
        priority_point_delta=row.priority_point_delta,
        starbases_owned=row.starbases,
        is_after_ship_limit=False,
        planet_delta=row.planet_delta,
        starbase_delta=row.starbase_delta,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )


def _pairing_and_idle_dock(observation, *, peer_rows=(), settings=None):
    row = public_scoreboard_row_from_observation(observation)
    pairing = classify_public_scoreboard_pairing(
        row,
        peer_rows,
        settings=settings,
        is_after_ship_limit=observation.is_after_ship_limit,
    )
    idle_dock = transfer_budget_for_row(
        row,
        settings=settings,
        is_after_ship_limit=observation.is_after_ship_limit,
    )
    return pairing, idle_dock


def _emit(observation, catalog, *, records=(), peer_rows=(), settings=None, this_turn_ships=()):
    pairing, idle_dock = _pairing_and_idle_dock(observation, peer_rows=peer_rows, settings=settings)
    return emit_uncharacterized_roster(
        observation,
        pairing,
        idle_dock,
        prior_ledger=FleetAcquisitionLedger(
            player_id=observation.player_id,
            records=list(records),
        ),
        this_turn_ships=this_turn_ships,
        hulls_by_id=catalog["hulls_by_id"],
        engines_by_id=catalog["engines_by_id"],
        beams_by_id=catalog["beams_by_id"],
        torpedos_by_id=catalog["torpedos_by_id"],
        buildable_hull_ids=catalog["buildable_hull_ids"],
    )


def _envelope_warship(*, max_2x: int) -> FleetShipRecord:
    return FleetShipRecord(
        record_id="envelope-warship",
        events=[_scoreboard_class_event("warship")],
        build_option_sets=[
            FleetBuildOptionSet(
                military_score_delta_2x_min=0,
                military_score_delta_2x_max=max_2x,
            )
        ],
    )


def _departures(placeholders) -> list[dict[str, object]]:
    return [entry for entry in placeholders if entry.get("id") == PLACEHOLDER_DEPARTURE_ID]


def _payload_from_result(result: InferenceResult) -> dict[str, object]:
    return inference_api_payload(
        result,
        summary=format_inference_summary(result),
        diagnostics=result.diagnostics,
    )


def _peer_score(sample_turn, *, ownerid: int, shipchange: int, militarychange: int):
    """A peer row with no starbases, so none of its count change is its own build."""
    return replace(
        sample_turn.scores[0],
        ownerid=ownerid,
        shipchange=shipchange,
        freighterchange=0,
        militarychange=militarychange,
        planetchange=0,
        starbasechange=0,
        starbases=0,
        prioritypointchange=0,
    )


def test_unknown_loss_bound_arithmetic():
    assert unknown_loss_bound_2x(1000, 200) == 800
    assert unknown_loss_bound_2x(1000, 1000) == 0
    assert unknown_loss_bound_2x(1000, 2000) == 0


def test_net_minus_one_warship_unpinned_emits_departure_and_bound(
    sample_turn, synthetic_catalog_context
):
    observation = _observation(warship_delta=-1, freighter_delta=0, military_delta_2x=-40)
    product = _emit(
        observation,
        synthetic_catalog_context,
        records=(_singleton_unknown_hull_warship(),),
    )
    departures = product.placeholder_departures
    assert product.leftover.kind == "unknown_loss_bound"
    assert isinstance(product.leftover, UnknownLossBoundLeftover)
    assert len(departures) == 1
    assert departures[0].ship_class == "warship"
    assert departures[0].count == 1
    assert product.lattice_signatures == ()

    result = refused_ladder_result(
        observation,
        without_player_minefields(sample_turn, observation.player_id),
        _singleton_unknown_hull_warship(),
    )
    assert result.status == STATUS_UNCHARACTERIZED_ROSTER
    assert result.solutions == ()
    assert isinstance(result.leftover, UnknownLossBoundLeftover)
    payload = _payload_from_result(uncharacterized_roster_result(product))
    wire_departures = _departures(payload["placeholders"])
    assert payload["solutions"] == []
    assert payload["leftover"]["kind"] == "unknown_loss_bound"
    assert "unexplainedMilitaryDelta2x" not in payload
    assert len(wire_departures) == 1
    assert wire_departures[0]["shipClass"] == "warship"
    assert "hullId" not in wire_departures[0]
    assert "militaryScoreDelta2xMin" not in wire_departures[0]
    assert all("objectiveValue" not in entry for entry in payload["latticeSignatures"])


def test_bound_from_remainder_envelopes(synthetic_catalog_context):
    observation = _observation(warship_delta=-1, freighter_delta=0, military_delta_2x=-1000)
    product = _emit(
        observation,
        synthetic_catalog_context,
        records=(_envelope_warship(max_2x=200),),
    )
    assert product.leftover == UnknownLossBoundLeftover(lower_bound_2x=800)

    zero_bound = _emit(
        observation,
        synthetic_catalog_context,
        records=(_envelope_warship(max_2x=2000),),
    )
    assert zero_bound.leftover == UnknownLossBoundLeftover(lower_bound_2x=0)
    assert zero_bound.leftover.kind == "unknown_loss_bound"


def test_idle_dock_k1_net0_emits_both_lattice_signatures(sample_turn):
    observation = _observation_from_row(birds_row())
    result = refused_ladder_result(
        observation,
        without_player_minefields(sample_turn, observation.player_id),
    )
    assert result.status == STATUS_UNCHARACTERIZED_ROSTER
    assert result.solutions == ()
    assert result.diagnostics["satAdmitted"] is False
    assert [entry.ship_class for entry in result.lattice_signatures] == [
        "warship",
        "freighter",
    ]
    assert all(isinstance(entry.build, PlaceholderBuild) for entry in result.lattice_signatures)
    payload = _payload_from_result(result)
    assert payload["solutions"] == []
    assert "objectiveValue" not in payload
    assert len(payload["latticeSignatures"]) == 2
    for entry in payload["latticeSignatures"]:
        assert "objectiveValue" not in entry
        assert entry["build"]["count"] == 1
        assert entry["departure"]["count"] == 1
        assert entry["departure"]["shipClass"] == entry["shipClass"]
    assert result.placeholder_departures == ()
    assert _departures(result.placeholders) == []


def test_batch_refused_row_keeps_its_departures_leftover_and_signatures(sample_turn):
    observation = _idle_dock_observation(warship=-1, freighter=-1, built=1, military_2x=-40)
    turn = replace(
        without_player_minefields(sample_turn, observation.player_id),
        scores=(),
    )
    prior_fleet = prior_fleet_without_max_tech(_singleton_unknown_hull_warship())
    payload = analytic._run_solver_inference_path(
        lambda: solve_with_policy_ladder(observation, turn, prior_fleet=prior_fleet),
        turn,
        observation,
        catalog=None,
    ).payload
    assert payload["status"] == STATUS_UNCHARACTERIZED_ROSTER
    assert payload["leftover"]["kind"] == "unknown_loss_bound"
    assert [entry["shipClass"] for entry in _departures(payload["placeholders"])] == [
        "warship",
        "freighter",
    ]
    assert [entry["shipClass"] for entry in payload["latticeSignatures"]] == [
        "warship",
        "freighter",
    ]


def test_two_class_drop_with_hidden_departure_counts_only_hidden_in_signatures(
    sample_turn, synthetic_catalog_context
):
    observation = _idle_dock_observation(warship=-1, freighter=-1, built=1, military_2x=-40)
    product = _emit(
        observation,
        synthetic_catalog_context,
        records=(_singleton_unknown_hull_warship(),),
        settings=sample_turn.settings,
    )
    assert [entry.ship_class for entry in product.lattice_signatures] == [
        "warship",
        "freighter",
    ]
    for entry in product.lattice_signatures:
        assert entry.build.count == 1
        assert entry.departure.count == 1
    assert [(entry.ship_class, entry.count) for entry in product.placeholder_departures] == [
        ("warship", 1),
        ("freighter", 1),
    ]


def _idle_dock_observation(*, warship: int, freighter: int, built: int, military_2x: int = -1000):
    """A row on the idle-dock PP lattice with ``built`` ships built this turn."""
    starbases = max(built, 1)
    return _observation(
        warship_delta=warship,
        freighter_delta=freighter,
        military_delta_2x=military_2x,
        starbases_owned=starbases,
        priority_point_delta=2 * (starbases - built),
    )


@pytest.mark.parametrize(
    ("warship", "freighter", "built"),
    [(0, 0, 1), (0, -1, 1), (-1, 0, 1), (-1, -1, 1), (1, 0, 3), (1, -1, 3), (-2, 1, 3)],
)
def test_each_lattice_signature_closes_the_class_columns_and_the_build_count(
    sample_turn, synthetic_catalog_context, warship, freighter, built
):
    product = _emit(
        _idle_dock_observation(warship=warship, freighter=freighter, built=built),
        synthetic_catalog_context,
        settings=sample_turn.settings,
    )
    placeholder_builds = {"warship": 0, "freighter": 0}
    for entry in product.placeholders:
        is_warship = entry["id"] == UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID
        placeholder_builds["warship" if is_warship else "freighter"] += entry["count"]
    assert [entry.ship_class for entry in product.lattice_signatures] == ["warship", "freighter"]
    for signature in product.lattice_signatures:
        builds = dict(placeholder_builds)
        builds[signature.ship_class] += signature.build.count
        departures = {"warship": 0, "freighter": 0}
        for departure in (*product.placeholder_departures, signature.departure):
            departures[departure.ship_class] += departure.count
        assert builds["warship"] - departures["warship"] == warship
        assert builds["freighter"] - departures["freighter"] == freighter
        assert sum(builds.values()) == built


def test_unknown_loss_bound_allows_a_hidden_departure_to_be_a_warship(
    sample_turn, synthetic_catalog_context
):
    product = _emit(
        _idle_dock_observation(warship=0, freighter=-1, built=1),
        synthetic_catalog_context,
        records=(_envelope_warship(max_2x=200),),
        settings=sample_turn.settings,
    )
    assert product.leftover == UnknownLossBoundLeftover(lower_bound_2x=800)


def test_unknown_loss_bound_counts_a_traded_warship_and_the_hidden_departure(
    sample_turn, synthetic_catalog_context
):
    product = _emit(
        _idle_dock_observation(warship=-1, freighter=1, built=1),
        synthetic_catalog_context,
        records=(_envelope_warship(max_2x=200), _envelope_warship(max_2x=200)),
        peer_rows=(_peer_row(3, warship=1, freighter=-1, military_2x=1000),),
        settings=sample_turn.settings,
    )
    assert product.leftover == UnknownLossBoundLeftover(lower_bound_2x=600)


_UNEXPLAINED_2X = 1000


def _race_warship_construction_max_2x(catalog) -> int:
    _, race_max_2x = warship_construction_envelope_2x(
        hulls_by_id=catalog["hulls_by_id"],
        engines_by_id=catalog["engines_by_id"],
        beams_by_id=catalog["beams_by_id"],
        torpedos_by_id=catalog["torpedos_by_id"],
        buildable_hull_ids=catalog["buildable_hull_ids"],
    )
    return race_max_2x


def _unknown_class_record() -> FleetShipRecord:
    return FleetShipRecord(record_id="unknown-class")


@pytest.mark.parametrize(
    ("warship_delta", "records", "enveloped_2x", "ships_at_race_max"),
    [
        (-1, (_envelope_warship(max_2x=200), _envelope_warship(max_2x=300)), 300, 0),
        (-1, (_envelope_warship(max_2x=200), _class_only_freighter_record()), 200, 0),
        (-1, (_envelope_warship(max_2x=200), _class_only_warship_record()), 0, 1),
        (-1, (_envelope_warship(max_2x=200), _unknown_class_record()), 0, 1),
        (-2, (_envelope_warship(max_2x=200),), 200, 1),
        (-2, (), 0, 2),
        (0, (_envelope_warship(max_2x=200),), 200, 0),
        (0, (_class_only_warship_record(),), 0, 1),
        (0, (), 0, 1),
    ],
    ids=[
        "enough envelopes",
        "a freighter cannot be the lost warship",
        "a warship without an envelope can be the one lost",
        "a record of unknown class can be the one lost",
        "one envelope for two lost",
        "no records for two lost",
        "swap with an envelope",
        "swap without an envelope",
        "swap with no records",
    ],
)
def test_unknown_loss_bound_allows_for_every_warship_that_can_have_left(
    synthetic_catalog_context, warship_delta, records, enveloped_2x, ships_at_race_max
):
    """A flat row here is a same-class swap, so one warship left that no column shows."""
    race_max_2x = _race_warship_construction_max_2x(synthetic_catalog_context)
    observed_drop_2x = _UNEXPLAINED_2X + enveloped_2x + ships_at_race_max * race_max_2x
    product = _emit(
        _observation(
            warship_delta=warship_delta, freighter_delta=0, military_delta_2x=-observed_drop_2x
        ),
        synthetic_catalog_context,
        records=records,
        peer_rows=(_peer_row(3, warship=0, military_2x=observed_drop_2x),),
    )
    assert product.leftover == UnknownLossBoundLeftover(lower_bound_2x=_UNEXPLAINED_2X)


def test_unknown_loss_bound_leaves_out_a_warship_still_owned_this_turn(
    sample_turn, synthetic_catalog_context
):
    still_owned = replace(
        _class_only_warship_record(), fields=FleetShipRecordFields(ship_id=FleetFieldKnown(10))
    )
    observation = _observation(warship_delta=-1, freighter_delta=0, military_delta_2x=-1200)
    product = _emit(
        observation,
        synthetic_catalog_context,
        records=(_envelope_warship(max_2x=200), still_owned),
        this_turn_ships=(replace(sample_turn.ships[0], id=10, ownerid=observation.player_id),),
    )
    assert product.leftover == UnknownLossBoundLeftover(lower_bound_2x=_UNEXPLAINED_2X)


def test_refused_swap_has_no_placeholder_departure(synthetic_catalog_context):
    product = _emit(
        _observation(warship_delta=0, freighter_delta=0, military_delta_2x=-40),
        synthetic_catalog_context,
        peer_rows=(_peer_row(3, warship=0, military_2x=40),),
    )
    assert product.placeholder_departures == ()


def test_refused_drop_keeps_its_receiver_beside_one_placeholder_departure(
    sample_turn, synthetic_catalog_context
):
    observation = _observation(warship_delta=-1, freighter_delta=0, military_delta_2x=-40)
    peer = _peer_row(3, warship=1, military_2x=40)
    pairing, idle_dock = _pairing_and_idle_dock(observation, peer_rows=(peer,))
    assert pairing.matches[0].family == "gift"
    admission = resolve_military_sat_admission(
        observation,
        pairing=pairing,
        idle_dock=idle_dock,
        prior_ledger=FleetAcquisitionLedger(
            player_id=observation.player_id,
            records=[_singleton_unknown_hull_warship()],
        ),
        this_turn_ships=(),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert admission.admitted is False

    turn = replace(
        without_player_minefields(sample_turn, observation.player_id),
        scores=(_peer_score(sample_turn, ownerid=3, shipchange=1, militarychange=20),),
    )
    result = refused_ladder_result(
        observation,
        turn,
        _singleton_unknown_hull_warship(),
    )
    assert result.status == STATUS_UNCHARACTERIZED_ROSTER
    assert result.solutions == ()
    assert result.placeholder_departures == (PlaceholderDeparture(ship_class="warship", count=1),)
    assert result.departure_receivers == (
        DepartureReceiver(ship_class="warship", player_id=3, max_count=1, shared_total=None),
    )
    payload = _payload_from_result(result)
    assert _departures(payload["placeholders"]) == [
        {"id": PLACEHOLDER_DEPARTURE_ID, "shipClass": "warship", "count": 1}
    ]


def test_hidden_departure_with_a_freighter_receiver_is_not_on_the_placeholders(
    sample_turn, synthetic_catalog_context
):
    product = _emit(
        _idle_dock_observation(warship=0, freighter=-1, built=1),
        synthetic_catalog_context,
        peer_rows=(_peer_row(3, warship=0, freighter=1, military_2x=0),),
        settings=sample_turn.settings,
    )
    assert product.departure_receivers == (
        DepartureReceiver(ship_class="freighter", player_id=3, max_count=1, shared_total=None),
    )
    assert product.placeholder_departures == (
        PlaceholderDeparture(ship_class="freighter", count=1),
    )
    assert [signature.departure for signature in product.lattice_signatures] == [
        PlaceholderDeparture(ship_class="warship", count=1),
        PlaceholderDeparture(ship_class="freighter", count=1),
    ]


def test_freighter_only_unpin_keeps_point_leftover(sample_turn, monkeypatch):
    sat_calls: list = []

    def _solve(problem, **kwargs):
        sat_calls.append(problem)
        return InferenceResult(status="exact", solutions=(), diagnostics={})

    monkeypatch.setattr(
        "api.analytics.military_score_inference.policy_ladder_tier_step.solve_inference_problem",
        _solve,
    )
    monkeypatch.setattr(
        "api.analytics.military_score_inference.policy_ladder.leftover_0_solutions",
        lambda solutions, *_args, **_kwargs: list(solutions),
    )
    observation = _observation(warship_delta=0, freighter_delta=-1, military_delta_2x=22)
    result, catalog, _problem, attempted, _ = solve_with_policy_ladder(
        observation,
        without_player_minefields(sample_turn, observation.player_id),
        prior_fleet=prior_fleet_without_max_tech(_class_only_freighter_record()),
    )
    assert result.status != STATUS_UNCHARACTERIZED_ROSTER
    assert catalog is not None
    assert attempted
    assert sat_calls
    residual = InferenceResult(status="moderate_residual", solutions=(), diagnostics={})
    payload = inference_api_payload(
        residual,
        summary=format_inference_summary(residual),
        diagnostics={},
        observation=observation,
        placeholders=[],
        unexplained_military_delta_2x=observation.military_delta_2x,
    )
    assert payload["unexplainedMilitaryDelta2x"] == 22
    assert "leftover" not in payload


def test_unknown_military_ship_stays_positive_count(synthetic_catalog_context):
    drop = _emit(
        _observation(warship_delta=-1, freighter_delta=0, military_delta_2x=-40),
        synthetic_catalog_context,
        records=(_singleton_unknown_hull_warship(),),
    )
    assert all(
        entry.get("id") != UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID for entry in drop.placeholders
    )
    assert all(
        not (
            entry.get("hullId") == UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID
            and isinstance(entry.get("count"), int)
            and entry["count"] <= 0
        )
        for entry in drop.placeholders
    )

    hidden_build = _emit(
        _observation(warship_delta=1, freighter_delta=0, military_delta_2x=40),
        synthetic_catalog_context,
    )
    builds = [
        entry
        for entry in hidden_build.placeholders
        if entry.get("id") == UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID
    ]
    assert len(builds) == 1
    assert builds[0]["count"] > 0


def test_leftover_codec_does_not_encode_bound_as_point():
    bound = UnknownLossBoundLeftover(lower_bound_2x=800)
    wire = leftover_to_json(bound)
    assert wire == {"kind": "unknown_loss_bound", "lowerBound2x": 800}
    assert "unexplainedMilitaryDelta2x" not in wire
    assert leftover_from_json(wire) == bound
    point = PointLeftover(unexplained_military_delta_2x=22)
    assert leftover_from_json(leftover_to_json(point)) == point
    with pytest.raises(UncharacterizedRosterCodecError, match="unexplainedMilitaryDelta2x"):
        leftover_from_json(
            {
                "kind": "unknown_loss_bound",
                "lowerBound2x": 800,
                "unexplainedMilitaryDelta2x": 800,
            }
        )


def test_placeholder_departure_codec_round_trip():
    departure = PlaceholderDeparture(ship_class="warship", count=2)
    wire = placeholder_departure_to_json(departure)
    assert wire["id"] == PLACEHOLDER_DEPARTURE_ID
    assert "hullId" not in wire
    assert placeholder_departure_from_json(wire) == departure


def test_lattice_signature_codec_round_trip():
    signature = LatticeSignature(
        ship_class="warship",
        build=PlaceholderBuild(
            id=UNKNOWN_MILITARY_SHIP_PLACEHOLDER_ID,
            hull_id=UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID,
            count=1,
            build_slot_usage=1,
            military_score_delta_2x_min=0,
            military_score_delta_2x_max=40,
        ),
        departure=PlaceholderDeparture(ship_class="warship", count=1),
    )
    wire = lattice_signature_to_json(signature)
    assert "objectiveValue" not in wire
    assert wire["build"]["hullId"] == UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID
    assert lattice_signature_from_json(wire) == signature
    with pytest.raises(UncharacterizedRosterCodecError, match="objectiveValue"):
        lattice_signature_from_json({**wire, "objectiveValue": 1})


def test_exact_set_departure_pin_codec_round_trip():
    pin = ExactSetDeparturePin(
        ship_class="warship",
        records=(
            ExactSetPinRecord(record_id="r1", disposition="lost"),
            ExactSetPinRecord(
                record_id="r2",
                disposition="traded",
                counterparty_player_id=5,
            ),
        ),
    )
    wire = departure_pins_to_json((pin,))
    assert wire == [
        {
            "kind": "exact_set",
            "shipClass": "warship",
            "records": [
                {"recordId": "r1", "disposition": "lost"},
                {
                    "recordId": "r2",
                    "disposition": "traded",
                    "counterpartyPlayerId": 5,
                },
            ],
        }
    ]
    assert departure_pins_from_json(wire) == (pin,)
    with pytest.raises(UncharacterizedRosterCodecError, match="counterpartyPlayerId"):
        departure_pins_from_json(
            [
                {
                    "kind": "exact_set",
                    "shipClass": "warship",
                    "records": [
                        {
                            "recordId": "r1",
                            "disposition": "lost",
                            "counterpartyPlayerId": 5,
                        }
                    ],
                }
            ]
        )


def test_product_payload_fields_omits_point_leftover_for_roster():
    product = product_payload_fields(STATUS_UNCHARACTERIZED_ROSTER, leftover=22)
    assert product.status == STATUS_UNCHARACTERIZED_ROSTER
    assert product.placeholders == []
    assert product.unexplained_military_delta_2x is None
    assert product.leftover is None
    assert product.lattice_signatures is None


def test_wire_complete_reconstruction_keeps_roster_leftover_and_signatures():
    reconstructed = product_fields_from_wire_complete(
        {
            "status": STATUS_UNCHARACTERIZED_ROSTER,
            "leftover": {"kind": "unknown_loss_bound", "lowerBound2x": 800},
            "latticeSignatures": [
                {
                    "shipClass": "warship",
                    "build": {"id": "unknown_military_ship", "count": 1},
                    "departure": {
                        "id": PLACEHOLDER_DEPARTURE_ID,
                        "shipClass": "warship",
                        "count": 1,
                    },
                }
            ],
            "placeholders": [],
            "unexplainedMilitaryDelta2x": 22,
        }
    )
    assert reconstructed.status == STATUS_UNCHARACTERIZED_ROSTER
    assert reconstructed.unexplained_military_delta_2x is None
    assert reconstructed.leftover == {"kind": "unknown_loss_bound", "lowerBound2x": 800}
    assert reconstructed.lattice_signatures is not None
    assert reconstructed.lattice_signatures[0]["shipClass"] == "warship"


def test_product_fields_from_persisted_row_keeps_roster_leftover_and_signatures():
    leftover = {"kind": "unknown_loss_bound", "lowerBound2x": 800}
    signatures = [
        {
            "shipClass": "warship",
            "build": {"id": "unknown_military_ship", "count": 1},
            "departure": {
                "id": PLACEHOLDER_DEPARTURE_ID,
                "shipClass": "warship",
                "count": 1,
            },
        }
    ]
    product = product_fields_from_persisted_row(
        PersistedInferenceRow(
            status=STATUS_UNCHARACTERIZED_ROSTER,
            summary="Uncharacterized roster",
            solution_count=0,
            is_complete=True,
            solutions=[],
            placeholders=[],
            unexplained_military_delta_2x=22,
            leftover=leftover,
            lattice_signatures=signatures,
        )
    )
    assert product.status == STATUS_UNCHARACTERIZED_ROSTER
    assert product.placeholders == []
    assert product.unexplained_military_delta_2x is None
    assert product.leftover == leftover
    assert product.lattice_signatures == signatures
