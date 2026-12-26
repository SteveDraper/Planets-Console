"""Exact sets of military totals: points, intervals and recorded ship values alike."""

from __future__ import annotations

import random
from itertools import combinations, product

import pytest
from api.analytics.military_score_inference.military_totals import MilitaryTotals
from api.analytics.military_score_inference.models import (
    CandidateAction,
    action_military_range_2x,
    candidate_military_subtotal_bounds_2x,
)
from api.analytics.military_score_inference.recorded_arrivals import (
    DonorRecordValues,
    RecordedArrivals,
)

from tests.fixtures.military_score_inference import recorded_arrivals

_EMPTY = MilitaryTotals.of(())


def _members(totals: MilitaryTotals) -> set[int]:
    if totals.is_empty:
        return set()
    return {total for total in range(totals.lowest, totals.highest + 1) if total in totals}


def _random_set(rng: random.Random) -> set[int]:
    if rng.random() < 0.5:
        low = rng.randint(-30, 30)
        return set(range(low, low + rng.randint(1, 20)))
    return {rng.randint(-40, 40) for _ in range(rng.randint(1, 8))}


def test_set_operations_agree_with_plain_sets() -> None:
    rng = random.Random(833)
    for _ in range(200):
        left, right = _random_set(rng), _random_set(rng)
        left_totals, right_totals = MilitaryTotals.of(left), MilitaryTotals.of(right)
        low, high = sorted((rng.randint(-50, 50), rng.randint(-50, 50)))
        target = rng.randint(-60, 60)

        assert _members(left_totals) == left
        assert (left_totals.lowest, left_totals.highest) == (min(left), max(left))
        assert _members(left_totals.plus(right_totals)) == {a + b for a in left for b in right}
        assert _members(left_totals.union(right_totals)) == left | right
        assert _members(left_totals.intersection(right_totals)) == left & right
        assert _members(left_totals.within(low, high)) == {a for a in left if low <= a <= high}
        assert _members(left_totals.within(None, high)) == {a for a in left if a <= high}
        assert _members(left_totals.within(low, None)) == {a for a in left if a >= low}
        assert _members(left_totals.subtracted_from(target)) == {target - a for a in left}
        assert _members(left_totals.plus_multiples(target, 1, 4)) == {
            a + target * count for a in left for count in range(1, 5)
        }
        assert left_totals.flags(low, high) == "".join(
            "1" if total in left else "0" for total in range(low, high + 1)
        )
        assert [
            total for low, high in left_totals.intervals() for total in range(low, high + 1)
        ] == sorted(left)
        assert left_totals.closest_to(target) == min(left, key=lambda a: (abs(a - target), a))


def test_an_empty_set_absorbs_sums_and_has_no_bounds() -> None:
    three = MilitaryTotals.of((3,))
    assert _EMPTY.is_empty
    assert MilitaryTotals.interval(5, 4) == _EMPTY
    assert three.plus(_EMPTY) == _EMPTY
    assert _EMPTY.plus_multiples(5, 0, 2) == _EMPTY
    assert three.plus_multiples(5, 2, 1) == _EMPTY
    assert _EMPTY.intervals() == ()
    assert MilitaryTotals.of((7, 3, 4, 5)).intervals() == ((3, 5), (7, 7))
    assert _EMPTY.flags(2, 4) == "000"
    assert three.flags(4, 3) == ""
    assert three.union(_EMPTY) == three
    assert _EMPTY.within(None, None) == _EMPTY
    assert _EMPTY.subtracted_from(4) == _EMPTY
    with pytest.raises(ValueError):
        _ = _EMPTY.lowest
    with pytest.raises(ValueError):
        _EMPTY.closest_to(0)


def test_a_wide_set_lists_each_run_once() -> None:
    runs = tuple((start, start + start % 3) for start in range(5, 60_000, 7))
    members = [total for low, high in runs for total in range(low, high + 1)]
    assert MilitaryTotals.of(members).intervals() == runs


def test_equal_sets_compare_equal_however_they_were_made() -> None:
    assert MilitaryTotals.interval(4, 6) == MilitaryTotals.of((6, 4, 5))
    assert MilitaryTotals(offset=0, bits=0b1000) == MilitaryTotals.of((3,))


def test_arrival_totals_take_one_value_from_each_of_that_many_records() -> None:
    values = ((100, 130), (200,), (130, 210), (400,))
    recorded = recorded_arrivals(*values)
    for count in range(len(values) + 1):
        expected = {
            sum(chosen) for records in combinations(values, count) for chosen in product(*records)
        }
        assert _members(recorded.totals(count)) == expected
    for count in range(1, len(values) + 1):
        assert [_members(totals) for totals in recorded.totals_with_each_record(count)] == [
            {
                sum(chosen)
                for records in combinations(range(len(values)), count)
                if index in records
                for chosen in product(*(values[record] for record in records))
            }
            for index in range(len(values))
        ]


def test_more_arrivals_than_priced_records_have_no_total() -> None:
    recorded = recorded_arrivals((100,), (200,))
    assert recorded.totals(3) == _EMPTY
    assert recorded.totals_with_each_record(3) == (_EMPTY, _EMPTY)


@pytest.mark.parametrize("values", [(), (0, 5), (5, 5), (7, 5)])
def test_record_values_must_be_ascending_distinct_and_positive(values) -> None:
    with pytest.raises(ValueError):
        DonorRecordValues(record_id="r", values_2x=values)


def test_recorded_arrivals_need_distinct_records() -> None:
    record = DonorRecordValues(record_id="r", values_2x=(5,))
    with pytest.raises(ValueError):
        RecordedArrivals(records=())
    with pytest.raises(ValueError):
        RecordedArrivals(records=(record, record))


def _action(**fields: object) -> CandidateAction:
    return CandidateAction(id="action", label="Action", **{"score_delta_2x": 0, **fields})


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        pytest.param(_action(score_delta_2x=15, upper_bound=2), {30}, id="point"),
        pytest.param(_action(score_delta_2x=-15, upper_bound=2), {-30}, id="negative-point"),
        pytest.param(
            _action(score_delta_2x_min=-2, score_delta_2x_max=1, upper_bound=2),
            {-4, -3, -2, -1, 0, 1, 2},
            id="interval",
        ),
        pytest.param(
            _action(recorded_arrivals=recorded_arrivals((10, 14), (20,)), upper_bound=2),
            {30, 34},
            id="recorded",
        ),
    ],
)
def test_action_totals_and_their_ends(action, expected) -> None:
    assert _members(action.totals_2x(2)) == expected
    assert candidate_military_subtotal_bounds_2x(action, 2) == (min(expected), max(expected))
    assert action.totals_2x(0) == MilitaryTotals.of((0,))


def test_recorded_range_runs_from_no_arrival_to_the_costliest_records() -> None:
    action = _action(recorded_arrivals=recorded_arrivals((10, 14), (20,)), upper_bound=2)
    assert action_military_range_2x(action) == (0, 34)


def test_a_recorded_action_has_no_interval_and_no_more_arrivals_than_records() -> None:
    recorded = recorded_arrivals((10,))
    with pytest.raises(ValueError):
        _action(recorded_arrivals=recorded, score_delta_2x_min=0, score_delta_2x_max=9)
    with pytest.raises(ValueError):
        _action(recorded_arrivals=recorded, upper_bound=2)
