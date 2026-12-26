"""Which arrivals a row offers: a donor's recorded ships, or the interval."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import pytest
from api.analytics.fleet.types import (
    CounterpartyFleet,
    CounterpartyFleetLoader,
    FleetFieldKnown,
    FleetLastSeen,
    FleetShipRecord,
)
from api.analytics.military_score_inference.actions import (
    ActionCatalog,
    build_action_catalog_from_turn,
)
from api.analytics.military_score_inference.catalog_reuse import ScoresCatalogReuse
from api.analytics.military_score_inference.donor_arrivals import DonorLedgerAccess
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceObservation,
    InferenceResult,
)
from api.analytics.military_score_inference.policy_ladder import solve_with_policy_ladder
from api.analytics.military_score_inference.public_scoreboard_pairing import PublicScoreboardRow
from api.analytics.military_score_inference.scoring import starbase_fighter_score_delta_2x
from api.analytics.military_score_inference.ship_first_overshoot import (
    ShipFirstOvershootPlan,
    solve_window_top_2x,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    ShipTransferCatalogFragment,
    build_ship_transfer_catalog_fragment,
    is_warship_arrival,
)
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_NO_EXACT_SOLUTION,
)
from api.analytics.military_score_inference.tier_policy import (
    ComponentFilter,
    resolve_tier_policies,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import DonorLedgerCoverage
from api.concepts.ship_build_military import warship_fill_values_2x
from api.models.space import Minefield

from tests.fixtures.military_sat_admission import donor_score, turn_with_peers
from tests.fixtures.military_score_inference import _observation, prior_fleet_without_max_tech
from tests.fixtures.ship_transfer_families import (
    _class_only_freighter_record,
    _class_only_warship_record,
    _known_warship_record,
    _peer_row,
    _singleton_unknown_hull_warship,
    _transfer_fragment_kwargs,
    _viewpoint_ship,
    known_spec_warship_military_2x,
    known_spec_warship_record,
)

DONOR_ID = 3
OTHER_DONOR_ID = 4

_UNKNOWN_CLASS = FleetShipRecord(record_id="class-unknown")


def _final(*records: FleetShipRecord) -> CounterpartyFleet:
    return CounterpartyFleet(status="final", active_records=records)


def _loader(fleets: dict[int, CounterpartyFleet]) -> CounterpartyFleetLoader:
    missing = CounterpartyFleet(status="missing", active_records=())
    return lambda player_id: fleets.get(player_id, missing)


def _access(
    observation: InferenceObservation,
    load_fleet: CounterpartyFleetLoader,
    window_top_2x: int | None = None,
) -> DonorLedgerAccess:
    """Access for a row that solves the exact window, unless a window top is given."""
    if window_top_2x is None:
        window_top_2x = solve_window_top_2x(observation, None)
    return DonorLedgerAccess(load_fleet=load_fleet, solve_window_top_2x=window_top_2x)


@pytest.fixture
def cheapest_build_2x(synthetic_catalog_context) -> int:
    return min(
        fill_2x
        for hull in synthetic_catalog_context["hulls_by_id"].values()
        for fill_2x in warship_fill_values_2x(
            hull,
            engines_by_id=synthetic_catalog_context["engines_by_id"],
            beams_by_id=synthetic_catalog_context["beams_by_id"],
            torpedos_by_id=synthetic_catalog_context["torpedos_by_id"],
        )
    )


@pytest.fixture
def one_beam_2x(synthetic_catalog_context) -> int:
    return _known_warship_record(synthetic_catalog_context, beam_count=1)[1]


@pytest.fixture
def two_beams_2x(synthetic_catalog_context) -> int:
    return _known_warship_record(synthetic_catalog_context, beam_count=2)[1]


def _ship(record_id: str, *, beam_count: int) -> FleetShipRecord:
    return known_spec_warship_record(record_id, hull_id=24, beam_count=beam_count)


@pytest.fixture
def offers(synthetic_catalog_context, sample_turn):
    """Build the transfer fragment of a row whose donors each lost some warships."""

    def build(
        observation: InferenceObservation,
        fleets: dict[int, CounterpartyFleet] | None,
        *,
        load_fleet: CounterpartyFleetLoader | None = None,
        window_top_2x: int | None = None,
        donors: tuple[PublicScoreboardRow, ...] = (
            _peer_row(DONOR_ID, warship=-1, military_2x=-40),
        ),
        **kwargs,
    ) -> ShipTransferCatalogFragment:
        if fleets is not None:
            load_fleet = _loader(fleets)
        return build_ship_transfer_catalog_fragment(
            observation,
            peer_rows=donors,
            prior_fleet_records=(),
            settings=sample_turn.settings,
            donor_ledger_access=load_fleet and _access(observation, load_fleet, window_top_2x),
            **{**_transfer_fragment_kwargs(synthetic_catalog_context), **kwargs},
        )

    return build


def _one_arrival(military_delta_2x: int) -> InferenceObservation:
    """One warship more on a row that built nothing."""
    return _observation(military_delta_2x=military_delta_2x, warship_delta=1, starbases_owned=0)


def _arrivals(fragment: ShipTransferCatalogFragment) -> dict[int, CandidateAction]:
    return {
        action.counterparty_player_id: action
        for action in fragment.actions
        if action.warship_delta > 0
    }


def _record_values(action: CandidateAction) -> dict[str, tuple[int, ...]] | None:
    if action.recorded_arrivals is None:
        return None
    return {record.record_id: record.values_2x for record in action.recorded_arrivals.records}


def _coverage(
    status: str, *, player_id: int = DONOR_ID, unpriced: int = 0, inferred: int = 0
) -> DonorLedgerCoverage:
    return DonorLedgerCoverage(
        player_id=player_id,
        status=status,
        unpriced_warships=unpriced,
        inferred_warships=inferred,
    )


# --- One donor ---


def test_a_donor_with_priced_ships_offers_their_values(offers, one_beam_2x, two_beams_2x) -> None:
    fragment = offers(
        _one_arrival(two_beams_2x),
        {DONOR_ID: _final(_ship("one", beam_count=1), _ship("two", beam_count=2))},
    )
    action = _arrivals(fragment)[DONOR_ID]

    assert action.id == f"acquired:warship:from:{DONOR_ID}"
    assert _record_values(action) == {"one": (one_beam_2x,), "two": (two_beams_2x,)}
    assert action.score_delta_2x_min is None
    assert action.upper_bound == 1
    assert fragment.donor_ledgers == (_coverage("recorded"),)
    assert fragment.cheapest_warship_cost_2x == one_beam_2x


def test_a_priority_point_gap_donor_offers_its_recorded_ships_too(offers, two_beams_2x) -> None:
    donor = PublicScoreboardRow(
        player_id=DONOR_ID,
        warship_delta=0,
        freighter_delta=0,
        military_delta_2x=5000,
        starbases=1,
        priority_point_delta=0,
    )
    fragment = offers(
        _one_arrival(two_beams_2x),
        {DONOR_ID: _final(_ship("two", beam_count=2))},
        donors=(donor,),
    )
    assert _record_values(_arrivals(fragment)[DONOR_ID]) == {"two": (two_beams_2x,)}


@pytest.mark.parametrize(
    ("fleets", "coverage"),
    [
        pytest.param(None, _coverage("missing"), id="no-loader"),
        pytest.param({}, _coverage("missing"), id="no-stored-ledger"),
        pytest.param(
            {DONOR_ID: CounterpartyFleet(status="not_final", active_records=())},
            _coverage("not_final"),
            id="not-final",
        ),
        pytest.param({DONOR_ID: _final()}, _coverage("no_warships"), id="no-ships"),
        pytest.param(
            {DONOR_ID: _final(_class_only_freighter_record())},
            _coverage("no_warships"),
            id="freighters-only",
        ),
        pytest.param(
            {DONOR_ID: _final(_class_only_warship_record())},
            _coverage("unpriced", unpriced=1),
            id="no-priced-warship",
        ),
        pytest.param(
            {DONOR_ID: _final(_UNKNOWN_CLASS)},
            _coverage("unpriced", unpriced=1),
            id="unknown-class",
        ),
    ],
)
def test_a_donor_without_a_priced_ship_keeps_the_interval(offers, fleets, coverage) -> None:
    fragment = offers(_one_arrival(5000), fleets)
    action = _arrivals(fragment)[DONOR_ID]

    assert _record_values(action) is None
    assert (action.score_delta_2x_min, action.score_delta_2x_max) == (0, 40)
    assert fragment.donor_ledgers == (coverage,)
    assert fragment.cheapest_warship_cost_2x == 0


def test_unpriced_ships_are_counted_and_do_not_hide_the_priced_ones(offers) -> None:
    fragment = offers(
        _one_arrival(5000),
        {
            DONOR_ID: _final(
                _ship("priced", beam_count=2),
                _class_only_warship_record(),
                _UNKNOWN_CLASS,
                _class_only_freighter_record(),
            )
        },
    )
    assert set(_record_values(_arrivals(fragment)[DONOR_ID])) == {"priced"}
    assert fragment.donor_ledgers == (_coverage("partial", unpriced=2),)


def test_ships_priced_from_inferred_builds_are_counted(offers) -> None:
    fragment = offers(
        _one_arrival(5000),
        {DONOR_ID: _final(_ship("seen", beam_count=2), _singleton_unknown_hull_warship())},
    )
    assert fragment.donor_ledgers == (_coverage("recorded", inferred=1),)


@pytest.mark.parametrize("owner_id", [DONOR_ID, 5], ids=["donor", "third-player"])
def test_a_ship_of_unknown_class_seen_elsewhere_is_not_counted(offers, owner_id) -> None:
    unknown = replace(
        _UNKNOWN_CLASS,
        fields=replace(_UNKNOWN_CLASS.fields, ship_id=FleetFieldKnown(41)),
        last_seen=FleetLastSeen(turn=110, x=0, y=0),
    )
    fragment = offers(
        _one_arrival(5000),
        {DONOR_ID: _final(unknown)},
        this_turn_ships=(_viewpoint_ship(ship_id=41, ownerid=owner_id),),
    )
    assert fragment.donor_ledgers == (_coverage("no_warships"),)


def test_no_ledger_is_read_when_the_row_can_take_no_warship(offers) -> None:
    def fail(_player_id: int) -> CounterpartyFleet:
        raise AssertionError("a row without a forced arrival must not read ledgers")

    # An odd priority-point change leaves the build count unknown, so three starbases
    # can explain the rise although pairing still lists the donor.
    fragment = offers(
        _observation(military_delta_2x=5000, warship_delta=1, priority_point_delta=1),
        None,
        load_fleet=fail,
    )
    assert fragment.acquired_warship_cap == 0
    assert _record_values(_arrivals(fragment)[DONOR_ID]) is None
    assert fragment.donor_ledgers == ()
    assert fragment.cheapest_warship_cost_2x is None


# --- Whether the row can afford a recorded ship ---


def test_a_ship_worth_the_whole_rise_is_affordable(offers, two_beams_2x) -> None:
    fleets = {DONOR_ID: _final(_ship("two", beam_count=2))}
    affordable = offers(_one_arrival(two_beams_2x), fleets)
    too_expensive = offers(_one_arrival(two_beams_2x - 1), fleets)

    assert _record_values(_arrivals(affordable)[DONOR_ID]) is not None
    assert _record_values(_arrivals(too_expensive)[DONOR_ID]) is None
    # The status describes the ledger, not what the row offers.
    assert too_expensive.donor_ledgers == (_coverage("recorded"),)
    # The arrivals offered are intervals, so the rejected cost is not kept.
    assert too_expensive.cheapest_warship_cost_2x == 0


@pytest.mark.parametrize("transfers", [1, 5])
def test_fighters_moved_to_a_starbase_do_not_make_a_ship_affordable(
    offers, two_beams_2x, transfers
) -> None:
    shortfall_2x = transfers * starbase_fighter_score_delta_2x()
    assert 0 < shortfall_2x < two_beams_2x
    fragment = offers(
        _one_arrival(two_beams_2x - shortfall_2x),
        {DONOR_ID: _final(_ship("two", beam_count=2))},
    )
    assert _record_values(_arrivals(fragment)[DONOR_ID]) is None


def test_free_starbases_without_a_build_do_not_lower_the_cost(
    offers, one_beam_2x, two_beams_2x
) -> None:
    observation = _observation(
        military_delta_2x=one_beam_2x,
        warship_delta=1,
        starbases_owned=3,
        priority_point_delta=6,
    )
    fragment = offers(observation, {DONOR_ID: _final(_ship("two", beam_count=2))})

    assert one_beam_2x < two_beams_2x
    assert fragment.acquired_warship_cap == 1
    assert _record_values(_arrivals(fragment)[DONOR_ID]) is None


def test_the_overshoot_window_can_pay_for_a_ship_above_the_rise(offers, two_beams_2x) -> None:
    fragment = offers(
        _one_arrival(two_beams_2x - 20),
        {DONOR_ID: _final(_ship("two", beam_count=2))},
        window_top_2x=two_beams_2x,
    )
    assert _record_values(_arrivals(fragment)[DONOR_ID]) is not None


def test_a_build_beside_the_arrival_costs_the_cheapest_legal_warship(
    offers, cheapest_build_2x, two_beams_2x
) -> None:
    fleets = {DONOR_ID: _final(_ship("two", beam_count=2))}

    def fragment(military_delta_2x: int) -> ShipTransferCatalogFragment:
        return offers(
            _observation(military_delta_2x=military_delta_2x, warship_delta=2, starbases_owned=1),
            fleets,
        )

    cost_2x = cheapest_build_2x + two_beams_2x
    assert fragment(cost_2x).cheapest_warship_cost_2x == cost_2x
    assert _record_values(_arrivals(fragment(cost_2x))[DONOR_ID]) is not None
    assert _record_values(_arrivals(fragment(cost_2x - 1))[DONOR_ID]) is None
    assert fragment(cost_2x - 1).cheapest_warship_cost_2x == cheapest_build_2x


# --- Several arrivals ---


def _two_arrivals(military_delta_2x: int) -> InferenceObservation:
    return _observation(military_delta_2x=military_delta_2x, warship_delta=2, starbases_owned=0)


_TWO_DONORS = (
    _peer_row(DONOR_ID, warship=-1, military_2x=-40),
    _peer_row(OTHER_DONOR_ID, warship=-1, military_2x=-40),
)


def test_a_donor_that_lost_one_ship_pays_for_one_arrival(offers, one_beam_2x, two_beams_2x) -> None:
    fleets = {
        DONOR_ID: _final(_ship("a", beam_count=1), _ship("b", beam_count=1)),
        OTHER_DONOR_ID: _final(_ship("c", beam_count=2)),
    }
    cost_2x = one_beam_2x + two_beams_2x
    assert 2 * one_beam_2x < cost_2x
    affordable = offers(_two_arrivals(cost_2x), fleets, donors=_TWO_DONORS)
    too_expensive = offers(_two_arrivals(cost_2x - 1), fleets, donors=_TWO_DONORS)

    assert affordable.cheapest_warship_cost_2x == cost_2x
    assert all(_record_values(action) for action in _arrivals(affordable).values())
    assert not any(_record_values(action) for action in _arrivals(too_expensive).values())


def test_a_priced_donor_beside_an_interval_donor_keeps_its_values(offers, two_beams_2x) -> None:
    fragment = offers(
        _two_arrivals(two_beams_2x),
        {DONOR_ID: _final(_ship("two", beam_count=2))},
        donors=_TWO_DONORS,
    )
    arrivals = _arrivals(fragment)

    assert _record_values(arrivals[DONOR_ID]) == {"two": (two_beams_2x,)}
    assert _record_values(arrivals[OTHER_DONOR_ID]) is None
    assert fragment.donor_ledgers == (
        _coverage("recorded"),
        _coverage("missing", player_id=OTHER_DONOR_ID),
    )
    assert fragment.cheapest_warship_cost_2x == two_beams_2x


def test_more_arrivals_than_the_donors_have_priced_ships_keep_the_interval(offers) -> None:
    donors = (_peer_row(DONOR_ID, warship=-2, military_2x=-40),)
    one_ship = offers(
        _two_arrivals(5000),
        {DONOR_ID: _final(_ship("only", beam_count=1), _class_only_warship_record())},
        donors=donors,
    )
    two_ships = offers(
        _two_arrivals(5000),
        {DONOR_ID: _final(_ship("a", beam_count=1), _ship("b", beam_count=2))},
        donors=donors,
    )

    kept = _arrivals(one_ship)[DONOR_ID]
    assert (_record_values(kept), kept.upper_bound) == (None, 2)
    assert set(_record_values(_arrivals(two_ships)[DONOR_ID])) == {"a", "b"}


def test_a_recorded_donor_gives_at_most_the_ships_the_row_can_take(offers) -> None:
    # An odd priority-point change leaves the build count unknown, so one starbase can
    # explain one of the two ships, although the donor lost two.
    fragment = offers(
        _observation(
            military_delta_2x=5000, warship_delta=2, starbases_owned=1, priority_point_delta=1
        ),
        {DONOR_ID: _final(_ship("a", beam_count=1), _ship("b", beam_count=2))},
        donors=(_peer_row(DONOR_ID, warship=-2, military_2x=-40),),
    )
    action = _arrivals(fragment)[DONOR_ID]

    assert fragment.acquired_warship_cap == 1
    assert set(_record_values(action)) == {"a", "b"}
    assert action.upper_bound == 1


def test_a_row_with_three_arrivals_keeps_the_interval(offers) -> None:
    def fragment(arrival_count: int) -> ShipTransferCatalogFragment:
        return offers(
            _observation(military_delta_2x=5000, warship_delta=arrival_count, starbases_owned=0),
            {DONOR_ID: _final(*(_ship(name, beam_count=1) for name in "abcd"))},
            donors=(_peer_row(DONOR_ID, warship=-arrival_count, military_2x=-40),),
        )

    assert _record_values(_arrivals(fragment(2))[DONOR_ID]) is not None
    three = fragment(3)
    kept = _arrivals(three)[DONOR_ID]
    assert (_record_values(kept), kept.upper_bound) == (None, 3)
    assert three.cheapest_warship_cost_2x == 0
    # The status describes the ledger, not what the row offers.
    assert three.donor_ledgers == (_coverage("recorded"),)


# --- The window top a ladder uses ---


@pytest.mark.parametrize(
    ("plan", "top_2x"),
    [
        pytest.param(None, 1001, id="no-plan"),
        pytest.param(
            ShipFirstOvershootPlan(mode="off", cap_2x=None, overshoot_window_empty=True),
            1001,
            id="off",
        ),
        pytest.param(
            ShipFirstOvershootPlan(
                mode="exact_then_overshoot", cap_2x=60, overshoot_window_empty=False
            ),
            1060,
            id="exact-then-overshoot",
        ),
        pytest.param(
            ShipFirstOvershootPlan(mode="overshoot_only", cap_2x=60, overshoot_window_empty=False),
            1060,
            id="overshoot-only",
        ),
        pytest.param(
            ShipFirstOvershootPlan(mode="overshoot_only", cap_2x=0, overshoot_window_empty=True),
            1001,
            id="empty-overshoot-window",
        ),
    ],
)
def test_the_window_top_is_the_highest_total_a_solve_accepts(plan, top_2x) -> None:
    observation = _observation(military_delta_2x=1000, military_partition_slack_2x=1)
    assert solve_window_top_2x(observation, plan) == top_2x


# --- Whole ladder on the sample turn ---


# The one warship hull of the sample turn that player 8 is let build.
_WARSHIP_HULL_MASK = ResolvedHullCatalogMask(
    race_id=0,
    race_name="test",
    master_hull_ids=frozenset({24}),
    default_enabled_hull_ids=frozenset({24}),
    user_enabled_hull_ids=frozenset({24}),
)


def _build_and_arrival(military_delta_2x: int) -> InferenceObservation:
    """Two warships more on a row that built one: the other one arrived."""
    return _observation(
        military_delta_2x=military_delta_2x,
        warship_delta=2,
        starbases_owned=1,
        military_partition_slack_2x=1,
    )


def _solve(
    sample_turn,
    observation: InferenceObservation,
    load: CounterpartyFleetLoader,
    *,
    minefields: Sequence[Minefield] = (),
) -> tuple[InferenceResult, ActionCatalog, list[str]]:
    turn = turn_with_peers(sample_turn, observation, donor_score(sample_turn, DONOR_ID, warship=-1))
    result, catalog, _problem, attempted, _steps = solve_with_policy_ladder(
        observation,
        replace(turn, minefields=list(minefields)),
        resolved_mask=_WARSHIP_HULL_MASK,
        prior_fleet=prior_fleet_without_max_tech(),
        load_counterparty_fleet=load,
    )
    assert catalog is not None
    return result, catalog, attempted


def test_a_build_beside_a_recorded_arrival_names_the_ship_in_every_solution(sample_turn) -> None:
    ship_2x = known_spec_warship_military_2x(sample_turn, hull_id=24, beam_count=2)
    observation = _build_and_arrival(20_000)
    first_step = build_action_catalog_from_turn(
        observation,
        turn_with_peers(sample_turn, observation, donor_score(sample_turn, DONOR_ID, warship=-1)),
        policy_step=resolve_tier_policies()[0],
        resolved_mask=_WARSHIP_HULL_MASK,
    )
    favourite = max(
        (combo for combo in first_step.ship_build_combos if combo.warship_delta == 1),
        key=lambda combo: combo.probability_weight,
    )
    result, catalog, _attempted = _solve(
        sample_turn,
        _build_and_arrival(favourite.score_delta_2x + ship_2x),
        _loader({DONOR_ID: _final(_ship("given", beam_count=2), _ship("other", beam_count=1))}),
    )

    assert result.status == STATUS_EXACT
    assert catalog.donor_ledgers == (_coverage("recorded"),)
    arrivals = [
        action.arrival
        for solution in result.solutions
        for action in solution.actions
        if action.action_id == f"acquired:warship:from:{DONOR_ID}"
    ]
    assert len(arrivals) == len(result.solutions) > 0
    named = [[record.record_id for record in arrival.records] for arrival in arrivals]
    assert all(len(record_ids) == 1 for record_ids in named)
    assert ["given"] in named


@pytest.fixture
def unsolved_steps(monkeypatch) -> None:
    """Every step ends without a solution, so the ladder goes as far as it is let."""
    monkeypatch.setattr(
        "api.analytics.military_score_inference.policy_ladder_tier_step.solve_inference_problem",
        lambda _problem, **_kwargs: InferenceResult(
            status=STATUS_NO_EXACT_SOLUTION, solutions=(), diagnostics={}
        ),
    )


def test_a_ladder_reads_each_donor_ledger_once(sample_turn, unsolved_steps) -> None:
    loaded: list[int] = []

    def load(player_id: int) -> CounterpartyFleet:
        loaded.append(player_id)
        return _final(_ship("given", beam_count=2))

    _result, _catalog, attempted = _solve(sample_turn, _build_and_arrival(20_000), load)

    assert len(attempted) > 1
    assert loaded == [DONOR_ID]


def test_a_donor_keeps_its_first_reading_when_the_rows_own_fleet_changes(sample_turn) -> None:
    """Solutions held from an earlier step were priced with the arrivals of that reading."""
    observation = _build_and_arrival(20_000)
    turn = turn_with_peers(sample_turn, observation, donor_score(sample_turn, DONOR_ID, warship=-1))
    fleets: dict[int, CounterpartyFleet] = {}
    catalog_reuse = ScoresCatalogReuse()

    def catalog(*own_records: FleetShipRecord) -> ActionCatalog:
        return build_action_catalog_from_turn(
            observation,
            turn,
            policy_step=resolve_tier_policies()[0],
            resolved_mask=_WARSHIP_HULL_MASK,
            prior_fleet_records=own_records,
            catalog_reuse=catalog_reuse,
            donor_ledger_access=_access(observation, _loader(fleets)),
        )

    before = catalog()
    fleets[DONOR_ID] = _final(_ship("given", beam_count=2))
    after = catalog(_ship("own", beam_count=1))

    assert before.donor_ledgers == after.donor_ledgers == (_coverage("missing"),)
    arrivals = [
        [action for action in step.aggregate_actions if is_warship_arrival(action)]
        for step in (before, after)
    ]
    assert arrivals[0] == arrivals[1]
    assert len(arrivals[0]) == 1


def test_a_row_without_an_arrival_prices_its_warships_at_the_cheapest_catalog_build(
    sample_turn,
) -> None:
    observation = _observation(military_delta_2x=20_000, warship_delta=1, starbases_owned=1)
    catalog = build_action_catalog_from_turn(observation, turn_with_peers(sample_turn, observation))
    assert catalog.acquired_warship_cap == 0
    assert catalog.cheapest_warship_cost_2x is None
    assert catalog.donor_ledgers == ()


@pytest.mark.parametrize("mine_units", [0, 1000])
def test_a_ladder_that_solves_the_overshoot_window_can_pay_with_it(sample_turn, mine_units) -> None:
    own_minefield = Minefield(
        id=1,
        ownerid=8,
        isweb=False,
        ishidden=False,
        units=mine_units,
        infoturn=111,
        friendlycode="???",
        x=0,
        y=0,
        radius=31,
    )
    observation = _one_arrival(
        known_spec_warship_military_2x(sample_turn, hull_id=24, beam_count=2) - 2
    )
    _result, catalog, _attempted = _solve(
        sample_turn,
        observation,
        _loader({DONOR_ID: _final(_ship("given", beam_count=2))}),
        minefields=[own_minefield],
    )
    arrival = next(action for action in catalog.aggregate_actions if action.warship_delta > 0)
    assert (arrival.recorded_arrivals is not None) == (mine_units > 0)


def test_a_build_is_priced_over_all_the_players_hulls_not_those_of_the_step(sample_turn) -> None:
    observation = _build_and_arrival(20_000)
    turn = turn_with_peers(sample_turn, observation, donor_score(sample_turn, DONOR_ID, warship=-1))
    step = resolve_tier_policies()[0]
    freighters_only = replace(
        step,
        filters=replace(step.filters, hulls=ComponentFilter(all=True, component_ids=(15,))),
    )
    catalog = build_action_catalog_from_turn(
        observation,
        turn,
        policy_step=freighters_only,
        resolved_mask=_WARSHIP_HULL_MASK,
        donor_ledger_access=_access(
            observation, _loader({DONOR_ID: _final(_ship("two", beam_count=2))})
        ),
    )
    assert not any(combo.warship_delta for combo in catalog.ship_build_combos)
    assert catalog.cheapest_warship_cost_2x is not None
    assert catalog.cheapest_warship_cost_2x > known_spec_warship_military_2x(
        sample_turn, hull_id=24, beam_count=2
    )
