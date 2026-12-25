"""The least military a row's added warships can have, and whether it offers recorded ships."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.military_score_inference.models import CandidateAction
from api.analytics.military_score_inference.recorded_arrival_reach import (
    cheapest_warship_cost_2x,
    row_can_offer_recorded_arrivals,
)

from tests.fixtures.military_score_inference import recorded_warship_arrival


def _interval_arrival(player_id: int, *, upper_bound: int = 1) -> CandidateAction:
    return CandidateAction(
        id=f"acquired:warship:from:{player_id}",
        label="interval",
        score_delta_2x=0,
        score_delta_2x_min=0,
        score_delta_2x_max=5000,
        warship_delta=1,
        counterparty_player_id=player_id,
        upper_bound=upper_bound,
    )


def _cost(*arrivals: CandidateAction, count: int, builds: int = 0, build_2x: int | None = 100):
    return cheapest_warship_cost_2x(
        arrivals, arrival_count=count, build_count=builds, cheapest_build_2x=build_2x
    )


def test_an_arrival_costs_its_cheapest_recorded_value() -> None:
    donor = recorded_warship_arrival(3, a=(500, 700), b=(300, 900))
    assert _cost(donor, count=1) == 300


def test_two_arrivals_from_one_donor_are_two_records() -> None:
    donor = recorded_warship_arrival(3, a=(300, 310), b=(700,), c=(900,))
    assert _cost(donor, count=2) == 1000


def test_each_build_costs_the_cheapest_legal_warship() -> None:
    donor = recorded_warship_arrival(3, a=(300,))
    assert _cost(donor, count=1, builds=2) == 500


def test_a_donor_limited_to_one_ship_is_counted_once() -> None:
    cheap = replace(recorded_warship_arrival(3, a=(100,), b=(110,), c=(120,)), upper_bound=1)
    dear = replace(recorded_warship_arrival(4, d=(900,), e=(950,)), upper_bound=1)
    assert _cost(cheap, dear, count=2) == 1000
    assert _cost(cheap, count=2) is None


def test_an_interval_arrival_costs_nothing() -> None:
    recorded = recorded_warship_arrival(3, a=(400,), b=(600,))
    assert _cost(recorded, _interval_arrival(4), count=2) == 400
    assert _cost(recorded, _interval_arrival(4, upper_bound=2), count=2) == 0


def test_there_is_no_cost_when_the_donors_cannot_fill_the_arrivals() -> None:
    assert _cost(recorded_warship_arrival(3, a=(400,)), count=2) is None
    assert _cost(count=1) is None


def test_a_player_without_a_legal_warship_has_no_cost_for_a_build() -> None:
    donor = recorded_warship_arrival(3, a=(400,))
    assert _cost(donor, count=1, builds=1, build_2x=None) is None
    assert _cost(donor, count=1, builds=0, build_2x=None) == 400


@pytest.mark.parametrize(
    ("cost_2x", "is_affordable"),
    [(999, True), (1000, True), (1001, False), (None, False)],
)
def test_a_cost_is_affordable_up_to_the_top_of_the_window(cost_2x, is_affordable) -> None:
    assert (
        row_can_offer_recorded_arrivals(cost_2x, arrival_count=1, window_top_2x=1000)
        is is_affordable
    )


@pytest.mark.parametrize(("arrival_count", "can_offer"), [(1, True), (2, True), (3, False)])
def test_a_row_with_many_arrivals_offers_no_recorded_ships(arrival_count, can_offer) -> None:
    assert (
        row_can_offer_recorded_arrivals(0, arrival_count=arrival_count, window_top_2x=1000)
        is can_offer
    )
