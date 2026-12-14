"""Unit tests for inference hull category resolution."""

from dataclasses import replace

from api.analytics.military_score_inference.hull_catalog_mask import EMPIRE_AGGREGATOR_HULL_ID
from api.analytics.military_score_inference.hull_category import (
    possible_inference_hull_categories,
    resolve_fitting_hull_category,
    resolve_inference_hull_category,
)

from tests.fixtures.military_score_inference_prior_weights import (
    battleship_hull,
    beam_ship_hull,
    torpedo_hull,
)


def test_resolve_inference_hull_category_priority():
    freighter = replace(beam_ship_hull(), id=15, beams=0, launchers=0, fighterbays=0)
    assert resolve_inference_hull_category(freighter) == "true_freighter"
    assert resolve_inference_hull_category(beam_ship_hull(), beam_count=0, launcher_count=0) == (
        "weaponless_hull"
    )
    assert resolve_inference_hull_category(torpedo_hull(), beam_count=0, launcher_count=0) == (
        "weaponless_hull"
    )
    assert resolve_inference_hull_category(battleship_hull(), beam_count=0, launcher_count=0) == (
        "weaponless_hull"
    )
    carrier = replace(beam_ship_hull(), fighterbays=4, beams=0)
    assert resolve_inference_hull_category(carrier) == "carrier"
    assert resolve_inference_hull_category(torpedo_hull(), beam_count=1, launcher_count=2) == (
        "torpedo_ship"
    )
    assert resolve_inference_hull_category(battleship_hull(), beam_count=4, launcher_count=4) == (
        "battleship"
    )
    assert resolve_inference_hull_category(beam_ship_hull(), beam_count=2, launcher_count=0) == (
        "beam_ship"
    )


def test_the_aggregator_is_built_as_a_carrier_and_fitted_as_a_battleship():
    aggregator = replace(
        beam_ship_hull(), id=EMPIRE_AGGREGATOR_HULL_ID, beams=6, launchers=0, fighterbays=2
    )

    assert resolve_inference_hull_category(aggregator, beam_count=6) == "carrier"
    assert possible_inference_hull_categories(aggregator) == frozenset({"carrier"})
    assert resolve_fitting_hull_category(aggregator, beam_count=6) == "battleship"
    assert resolve_fitting_hull_category(aggregator) == "battleship"


def test_a_hull_without_an_override_is_fitted_in_its_build_category():
    for beam_count in (0, 2):
        assert resolve_fitting_hull_category(
            beam_ship_hull(), beam_count=beam_count
        ) == resolve_inference_hull_category(beam_ship_hull(), beam_count=beam_count)
