"""Rows whose rises the builds cannot explain: reserve, caps, admission and solve."""

from dataclasses import replace

import pytest
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.models import InferenceObservation, InferenceResult
from api.analytics.military_score_inference.policy_ladder import solve_with_policy_ladder
from api.analytics.military_score_inference.ship_transfer_families import (
    ACQUIRED_SHIP_ACTION_PREFIX,
    build_ship_transfer_catalog_fragment,
)
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.concepts.ship_build_military import ship_build_military_score_delta_2x
from api.models.game import TurnInfo
from api.models.player import Score

from tests.fixtures.military_sat_admission import peer_score, resolve_admission, turn_with_peers
from tests.fixtures.military_score_inference import _observation, prior_fleet_without_max_tech
from tests.fixtures.ship_transfer_families import (
    _class_flip_trade_catalog,
    _peer_row,
    _transfer_fragment_kwargs,
    known_spec_freighter_record,
    known_spec_warship_record,
)


def _donor_score(
    sample_turn: TurnInfo, player_id: int, *, warship: int = 0, freighter: int = 0
) -> Score:
    """A peer whose idle-dock PP shows no build, losing 40 (2x) per warship."""
    return replace(
        peer_score(
            sample_turn,
            ownerid=player_id,
            shipchange=warship,
            freighterchange=freighter,
            militarychange=20 * warship,
        ),
        starbases=0,
        prioritypointchange=0,
    )


def _solve(
    sample_turn: TurnInfo, observation: InferenceObservation, donors: tuple[Score, ...], *records
) -> tuple[InferenceResult, ActionCatalog]:
    result, catalog, *_ = solve_with_policy_ladder(
        observation,
        turn_with_peers(sample_turn, observation, *donors),
        prior_fleet=prior_fleet_without_max_tech(*records),
    )
    assert catalog is not None
    return result, catalog


def _acquired_caps(catalog: ActionCatalog) -> tuple[int | None, int | None, int | None]:
    return (
        catalog.acquired_warship_cap,
        catalog.acquired_freighter_cap,
        catalog.acquired_ship_cap,
    )


def _action_counts(result: InferenceResult) -> list[dict[str, int]]:
    return [
        {action.action_id: action.count for action in solution.actions}
        for solution in result.solutions
    ]


def test_two_arrivals_beside_a_freighter_drop_solve_with_both_donors(sample_turn):
    result, catalog = _solve(
        sample_turn,
        _observation(warship_delta=2, freighter_delta=-1, military_delta_2x=80, starbases_owned=0),
        (
            _donor_score(sample_turn, 3, warship=-1),
            _donor_score(sample_turn, 4, warship=-1),
        ),
        known_spec_freighter_record("freighter"),
    )
    assert _acquired_caps(catalog) == (2, 0, 2)
    assert result.status == STATUS_EXACT
    assert _action_counts(result) == [
        {
            "acquired:warship:from:3": 1,
            "acquired:warship:from:4": 1,
            "ship_departure:freighter:point:0": 1,
        }
    ]
    assert result.solutions[0].ship_builds == ()


def test_freighter_arrival_beside_a_warship_drop_solves_with_a_donor(sample_turn):
    records = [
        known_spec_warship_record(f"warship-{index}", hull_id=24, beam_count=2)
        for index in range(2)
    ]
    warship_military_2x = ship_build_military_score_delta_2x(
        next(hull for hull in sample_turn.hulls if hull.id == 24),
        next(engine for engine in sample_turn.engines if engine.id == 1),
        next(beam for beam in sample_turn.beams if beam.id == 1),
        None,
        beam_count=2,
        launcher_count=0,
    )
    result, catalog = _solve(
        sample_turn,
        _observation(
            warship_delta=-2,
            freighter_delta=1,
            military_delta_2x=-2 * warship_military_2x,
            starbases_owned=0,
        ),
        (_donor_score(sample_turn, 3, freighter=-1),),
        *records,
    )
    assert _acquired_caps(catalog) == (0, 1, 1)
    assert result.status == STATUS_EXACT
    assert _action_counts(result)[0] == {
        "acquired:freighter:from:3": 1,
        f"ship_departure:warship:point:{warship_military_2x}": 2,
    }


def test_a_row_whose_whole_rise_arrived_in_both_classes_solves_with_a_donor_each(sample_turn):
    result, catalog = _solve(
        sample_turn,
        _observation(warship_delta=1, freighter_delta=1, military_delta_2x=40, starbases_owned=0),
        (
            _donor_score(sample_turn, 3, warship=-1),
            _donor_score(sample_turn, 4, freighter=-1),
        ),
    )
    assert _acquired_caps(catalog) == (1, 1, 2)
    assert result.status == STATUS_EXACT
    assert _action_counts(result) == [
        {"acquired:warship:from:3": 1, "acquired:freighter:from:4": 1}
    ]


@pytest.mark.parametrize(
    ("warship", "freighter", "built", "reserved", "caps"),
    [
        # reserved is (warship, freighter); caps are (warship, freighter, total)
        (1, 0, 0, (1, 0), (1, 0, 1)),
        (0, 1, 0, (0, 1), (0, 1, 1)),
        (2, -1, 0, (2, 0), (2, 0, 2)),
        (2, -1, 1, (1, 0), (1, 0, 1)),
        (-2, 1, 0, (0, 1), (0, 1, 1)),
        (1, 1, 0, (1, 1), (1, 1, 2)),
        (1, 1, 1, (0, 0), (1, 1, 1)),
        (2, 1, 1, (1, 0), (2, 1, 2)),
        (1, 1, 2, (0, 0), (0, 0, 0)),
        (1, -1, 1, (0, 0), (0, 0, 0)),
    ],
)
def test_reserve_is_the_least_and_caps_are_the_most_forced_arrivals(
    sample_turn, synthetic_catalog_context, warship, freighter, built, reserved, caps
):
    fragment = build_ship_transfer_catalog_fragment(
        _observation(
            warship_delta=warship,
            freighter_delta=freighter,
            starbases_owned=3,
            priority_point_delta=2 * (3 - built),
        ),
        peer_rows=(),
        prior_fleet_records=(),
        settings=sample_turn.settings,
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    assert (
        fragment.reserved_incoming_warships,
        fragment.reserved_incoming_freighters,
    ) == reserved
    assert (
        fragment.acquired_warship_cap,
        fragment.acquired_freighter_cap,
        fragment.acquired_ship_cap,
    ) == caps


@pytest.mark.parametrize(
    ("warship", "freighter", "built", "refusal_reason"),
    [
        (2, -1, 0, None),
        (1, 1, 0, None),
        (2, 2, 0, None),
        (1, 1, 1, "unpinned_military_departure"),
        (2, 1, 1, "unpinned_military_departure"),
        (1, 1, 2, None),
    ],
)
def test_a_row_is_admitted_when_the_class_of_every_arrival_is_known(
    sample_turn, synthetic_catalog_context, warship, freighter, built, refusal_reason
):
    admission = resolve_admission(
        _observation(
            warship_delta=warship,
            freighter_delta=freighter,
            starbases_owned=2,
            priority_point_delta=2 * (2 - built),
        ),
        (known_spec_freighter_record("freighter"),),
        synthetic_catalog_context["hulls_by_id"],
        settings=sample_turn.settings,
    )
    assert admission.refusal_reason == refusal_reason


def test_unknown_build_count_caps_at_the_dock_bound_while_a_donor_covers_the_whole_rise(
    sample_turn, synthetic_catalog_context
):
    fragment = build_ship_transfer_catalog_fragment(
        _observation(
            warship_delta=2,
            freighter_delta=-1,
            military_delta_2x=80,
            starbases_owned=1,
            priority_point_delta=1,
        ),
        peer_rows=(_peer_row(3, warship=-2, military_2x=-80),),
        prior_fleet_records=(),
        settings=sample_turn.settings,
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    (acquired,) = fragment.actions
    assert acquired.id == f"{ACQUIRED_SHIP_ACTION_PREFIX}warship:from:3"
    assert acquired.upper_bound == 2
    assert fragment.reserved_incoming_warships == 1
    assert fragment.acquired_ship_cap == 1


def test_a_class_flip_trade_row_has_no_arrivals(synthetic_catalog_context):
    _, fragment, *_ = _class_flip_trade_catalog(synthetic_catalog_context)
    assert (
        fragment.reserved_incoming_warships,
        fragment.reserved_incoming_freighters,
        fragment.acquired_warship_cap,
        fragment.acquired_freighter_cap,
        fragment.acquired_ship_cap,
    ) == (0, 0, 0, 0, 0)
