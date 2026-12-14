"""Prior stand-ins for hulls that a standard setting introduces (replacements and additions)."""

from dataclasses import replace
from pathlib import Path

import yaml
from api.analytics.military_score_inference.prior_weights_resolve import (
    resolve_prior_weights_catalog,
)
from api.concepts.races import EVIL_EMPIRE_RACE_ID

from tests.fixtures.military_score_inference import _observation
from tests.fixtures.military_score_inference_prior_weights import beam_ship_hull
from tests.test_military_score_inference_prior_weights_asset import (
    _minimal_prior_weights_document,
)

SUPER_STAR_CARRIER_HULL_ID = 76
SUPER_STAR_CARRIER_PLUS_HULL_ID = 2076
SUPER_STAR_DESTROYER_HULL_ID = 69
MOSCOW_HULL_ID = 68
AGGREGATOR_HULL_ID = 123
MEDIUM_FREIGHTER_HULL_ID = 16
LARGE_FREIGHTER_HULL_ID = 17

AGGREGATOR = replace(beam_ship_hull(), id=AGGREGATOR_HULL_ID, beams=6, fighterbays=2)


def _write_asset(tmp_path: Path, hull_tables: dict[str, dict[int, int]]) -> Path:
    document = _minimal_prior_weights_document(
        hulls={
            "before_ship_limit": {"global": hull_tables},
            "after_ship_limit": {"global": hull_tables},
        },
    )
    (tmp_path / "prior_weights_standard.yaml").write_text(
        yaml.safe_dump(document),
        encoding="utf-8",
    )
    return tmp_path


def _catalog(sample_turn, base_dir: Path, *, buildable_hull_ids: frozenset[int], **settings):
    return resolve_prior_weights_catalog(
        _observation(),
        replace(sample_turn.settings, endturn=100, shiplimit=200, **settings),
        race_id=EVIL_EMPIRE_RACE_ID,
        buildable_hull_ids=buildable_hull_ids,
        hulls_by_id={AGGREGATOR_HULL_ID: AGGREGATOR},
        eligible_engine_ids=frozenset({1}),
        eligible_beam_ids=frozenset({1}),
        eligible_torp_ids=frozenset({1}),
        base_dir=base_dir,
    )


def test_replacement_child_takes_its_parents_mined_count(sample_turn, tmp_path: Path):
    base_dir = _write_asset(
        tmp_path,
        {"carrier": {SUPER_STAR_CARRIER_HULL_ID: 50, SUPER_STAR_DESTROYER_HULL_ID: 50}},
    )
    buildable = frozenset({SUPER_STAR_CARRIER_PLUS_HULL_ID, SUPER_STAR_DESTROYER_HULL_ID})

    on = _catalog(
        sample_turn, base_dir, buildable_hull_ids=buildable, sscarrierplusreplacessscarrier=True
    )
    off = _catalog(
        sample_turn, base_dir, buildable_hull_ids=buildable, sscarrierplusreplacessscarrier=False
    )

    def weight(catalog, hull_id):
        return catalog.hull_marginal_log_weight(hull_id, hull_category="carrier")

    assert weight(on, SUPER_STAR_CARRIER_PLUS_HULL_ID) == weight(on, SUPER_STAR_DESTROYER_HULL_ID)
    assert weight(off, SUPER_STAR_CARRIER_PLUS_HULL_ID) < weight(off, SUPER_STAR_DESTROYER_HULL_ID)


def test_added_hull_takes_the_mean_observed_count_in_its_category(sample_turn, tmp_path: Path):
    base_dir = _write_asset(
        tmp_path,
        {"carrier": {SUPER_STAR_DESTROYER_HULL_ID: 100, MOSCOW_HULL_ID: 20}},
    )
    buildable = frozenset({SUPER_STAR_DESTROYER_HULL_ID, MOSCOW_HULL_ID, AGGREGATOR_HULL_ID})

    on = _catalog(sample_turn, base_dir, buildable_hull_ids=buildable, empirehasaggregator=True)
    off = _catalog(sample_turn, base_dir, buildable_hull_ids=buildable, empirehasaggregator=False)

    def weight(catalog, hull_id):
        return catalog.hull_marginal_log_weight(hull_id, hull_category="carrier")

    assert weight(on, MOSCOW_HULL_ID) < weight(on, AGGREGATOR_HULL_ID)
    assert weight(on, AGGREGATOR_HULL_ID) < weight(on, SUPER_STAR_DESTROYER_HULL_ID)
    assert weight(off, AGGREGATOR_HULL_ID) < weight(off, MOSCOW_HULL_ID)


def test_added_hull_leaves_categories_it_cannot_resolve_to_unchanged(sample_turn, tmp_path: Path):
    base_dir = _write_asset(
        tmp_path,
        {"true_freighter": {MEDIUM_FREIGHTER_HULL_ID: 100, LARGE_FREIGHTER_HULL_ID: 300}},
    )
    buildable = frozenset({MEDIUM_FREIGHTER_HULL_ID, LARGE_FREIGHTER_HULL_ID, AGGREGATOR_HULL_ID})

    on = _catalog(sample_turn, base_dir, buildable_hull_ids=buildable, empirehasaggregator=True)
    off = _catalog(sample_turn, base_dir, buildable_hull_ids=buildable, empirehasaggregator=False)

    for hull_id in (MEDIUM_FREIGHTER_HULL_ID, LARGE_FREIGHTER_HULL_ID):
        assert on.hull_marginal_log_weight(
            hull_id, hull_category="true_freighter"
        ) == off.hull_marginal_log_weight(hull_id, hull_category="true_freighter")
