"""Which value each warship arrival has, and which donor records have it."""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference.arrival_assignment import (
    ArrivalAssignment,
    ArrivalRecord,
    assign_arrivals,
)
from api.analytics.military_score_inference.military_totals import MilitaryTotals
from api.analytics.military_score_inference.models import CandidateAction
from api.analytics.military_score_inference.recorded_arrivals import (
    DonorRecordValues,
    RecordedArrivals,
)


def _donor_id(player_id: int) -> str:
    return f"acquired:warship:from:{player_id}"


def _recorded(player_id: int, **values_by_record: tuple[int, ...]) -> CandidateAction:
    return CandidateAction(
        id=_donor_id(player_id),
        label=f"Acquired warship from player {player_id}",
        score_delta_2x=0,
        warship_delta=1,
        counterparty_player_id=player_id,
        upper_bound=len(values_by_record),
        recorded_arrivals=RecordedArrivals(
            records=tuple(
                DonorRecordValues(record_id=record_id, values_2x=values)
                for record_id, values in values_by_record.items()
            )
        ),
    )


def _interval(player_id: int, *, max_2x: int) -> CandidateAction:
    return CandidateAction(
        id=_donor_id(player_id),
        label=f"Acquired warship from player {player_id}",
        score_delta_2x=0,
        warship_delta=1,
        score_delta_2x_min=0,
        score_delta_2x_max=max_2x,
        counterparty_player_id=player_id,
        upper_bound=1,
    )


def _assign(
    *arrivals: tuple[CandidateAction, int],
    others: tuple[int, ...] = (0,),
    observed: int = 1000,
    window: tuple[int | None, int | None] | None = None,
) -> dict[int, tuple[int, dict[str, int]]] | None:
    """Stored total and listed records by donor; the window is exact unless given."""
    lower, upper = window if window is not None else (observed, observed)
    assignments = assign_arrivals(
        arrivals,
        other_totals=MilitaryTotals.of(others),
        window_lower=lower,
        window_upper=upper,
        observed_2x=observed,
    )
    if assignments is None:
        return None
    return {
        action.counterparty_player_id: (
            assignments[action.id].total_2x,
            {record.record_id: record.total_2x for record in assignments[action.id].records},
        )
        for action, _count in arrivals
    }


def test_one_record_fits() -> None:
    assert _assign((_recorded(1, a=(380, 420), b=(400,)), 1), others=(600,)) == {
        1: (400, {"b": 400})
    }


def test_records_that_share_the_value_are_all_named() -> None:
    donor = _recorded(1, a=(380, 400), b=(400,), c=(410,))
    assert _assign((donor, 1), others=(600,)) == {1: (400, {"a": 400, "b": 400})}


def test_two_of_several_records_name_every_record_of_a_fitting_pair() -> None:
    donor = _recorded(1, a=(400,), b=(600,), c=(450,), d=(550,), e=(500,))
    assert _assign((donor, 2)) == {1: (1000, {"a": 1000, "b": 1000, "c": 1000, "d": 1000})}


def test_two_donors_with_swapped_values_list_both_ways_round() -> None:
    first = _recorded(1, a=(300,), b=(500,))
    second = _recorded(2, c=(300,), d=(500,))
    assert _assign((second, 1), (first, 1), observed=800) == {
        1: (300, {"a": 300, "b": 500}),
        2: (500, {"c": 300, "d": 500}),
    }


def test_a_recorded_arrival_beside_an_interval_one_lists_every_record_that_leaves_room() -> None:
    interval = _interval(1, max_2x=1000)
    recorded = _recorded(2, a=(300,), b=(700,), too_large=(1100,))
    assert _assign((interval, 1), (recorded, 1)) == {
        1: (300, {}),
        2: (700, {"a": 300, "b": 700}),
    }


def test_the_lowest_split_is_stored_for_the_first_donor() -> None:
    first = _recorded(1, a=(300, 400), b=(500,))
    second = _recorded(2, c=(500, 600, 700))
    assert _assign((first, 1), (second, 1)) == {
        1: (300, {"a": 300, "b": 500}),
        2: (700, {"c": 700}),
    }


@pytest.mark.parametrize(
    ("values", "stored"),
    [
        # The window opens above the rise, so 380 cannot be used although it is nearer.
        pytest.param((380, 500), 500, id="overshoot-window"),
        # 500 explains 1100 and 900 explains 1500, although 900 is nearer the whole rise.
        pytest.param((500, 900), 500, id="explained-total-not-arrival-total"),
    ],
)
def test_the_explained_total_decides_inside_the_window(values, stored) -> None:
    donor = _recorded(1, a=values[:1], b=values[1:])
    fitting = "a" if stored == values[0] else "b"
    assert _assign((donor, 1), others=(600,), window=(1002, 2000)) == {
        1: (stored, {fitting: stored})
    }


def test_a_tie_around_the_rise_takes_the_lower_total() -> None:
    donor = _recorded(1, below=(390,), above=(410,))
    assert _assign((donor, 1), others=(600,), window=(900, 1100)) == {1: (390, {"below": 390})}


def test_an_interval_arrival_takes_what_the_window_needs_and_names_nothing() -> None:
    interval = _interval(1, max_2x=1000)
    assert _assign((interval, 1), others=(600,), window=(1002, 1400)) == {1: (402, {})}


def test_other_elements_with_several_totals_can_make_an_arrival_fit() -> None:
    donor = _recorded(1, a=(1500,))
    assert _assign((donor, 1), others=(-500, -200)) == {1: (1500, {"a": 1500})}


def test_no_total_in_the_window_gives_no_assignment() -> None:
    assert _assign((_recorded(1, a=(380,)), 1), others=(600,)) is None


def test_an_assignment_with_records_names_one_at_its_total() -> None:
    with pytest.raises(ValueError):
        ArrivalAssignment(total_2x=400, records=(ArrivalRecord(record_id="a", total_2x=380),))
    with pytest.raises(ValueError):
        ArrivalAssignment(total_2x=400, records=(ArrivalRecord(record_id="a", total_2x=400),) * 2)
