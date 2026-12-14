"""Prior stand-ins for hulls that a standard setting introduces (replacements and additions)."""

from dataclasses import replace
from pathlib import Path

import yaml
from api.analytics.military_score_inference.hull_catalog_mask import EMPIRE_AGGREGATOR_HULL_ID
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
AGGREGATOR_HULL_ID = EMPIRE_AGGREGATOR_HULL_ID
MEDIUM_FREIGHTER_HULL_ID = 16
LARGE_FREIGHTER_HULL_ID = 17
STARDRIVE_1_ENGINE_ID = 1
TRANSWARP_ENGINE_ID = 9

AGGREGATOR = replace(beam_ship_hull(), id=AGGREGATOR_HULL_ID, beams=6, fighterbays=2)


def _write_asset(tmp_path: Path, hull_tables: dict[str, dict[int, int]]) -> Path:
    document = _minimal_prior_weights_document(
        hulls={
            "before_ship_limit": {"global": hull_tables},
            "after_ship_limit": {"global": hull_tables},
        },
    )
    tmp_path.mkdir(parents=True, exist_ok=True)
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


def test_added_hull_takes_the_mean_count_of_its_build_category_peers(sample_turn, tmp_path: Path):
    base_dir = _write_asset(
        tmp_path,
        {"carrier": {SUPER_STAR_DESTROYER_HULL_ID: 100, MOSCOW_HULL_ID: 20}},
    )
    mined_dir = _write_asset(
        tmp_path / "mined",
        {
            "carrier": {
                SUPER_STAR_DESTROYER_HULL_ID: 100,
                MOSCOW_HULL_ID: 20,
                AGGREGATOR_HULL_ID: 60,
            }
        },
    )
    buildable = frozenset({SUPER_STAR_DESTROYER_HULL_ID, MOSCOW_HULL_ID, AGGREGATOR_HULL_ID})

    on = _catalog(sample_turn, base_dir, buildable_hull_ids=buildable, empirehasaggregator=True)
    off = _catalog(sample_turn, base_dir, buildable_hull_ids=buildable, empirehasaggregator=False)
    mined = _catalog(sample_turn, mined_dir, buildable_hull_ids=buildable, empirehasaggregator=True)

    def weight(catalog):
        return catalog.hull_marginal_log_weight(AGGREGATOR_HULL_ID, hull_category="carrier")

    assert weight(on) == weight(mined)
    assert weight(off) < weight(on)


def test_the_aggregator_is_built_among_carriers_and_fitted_with_battleship_engines(
    sample_turn, tmp_path: Path
):
    document = _minimal_prior_weights_document(
        hulls={
            band: {"global": {"carrier": {SUPER_STAR_DESTROYER_HULL_ID: 100}}}
            for band in ("before_ship_limit", "after_ship_limit")
        },
        components={
            band: {
                "carrier": {"engines": {STARDRIVE_1_ENGINE_ID: 90, TRANSWARP_ENGINE_ID: 10}},
                "battleship": {"engines": {STARDRIVE_1_ENGINE_ID: 10, TRANSWARP_ENGINE_ID: 90}},
            }
            for band in ("before_ship_limit", "after_ship_limit")
        },
    )
    (tmp_path / "prior_weights_standard.yaml").write_text(
        yaml.safe_dump(document), encoding="utf-8"
    )
    engines_by_id = {
        engine_id: replace(sample_turn.engines[0], id=engine_id)
        for engine_id in (STARDRIVE_1_ENGINE_ID, TRANSWARP_ENGINE_ID)
    }
    super_star_destroyer = replace(AGGREGATOR, id=SUPER_STAR_DESTROYER_HULL_ID)
    catalog = resolve_prior_weights_catalog(
        _observation(),
        replace(sample_turn.settings, endturn=100, shiplimit=200, empirehasaggregator=True),
        race_id=EVIL_EMPIRE_RACE_ID,
        buildable_hull_ids=frozenset({SUPER_STAR_DESTROYER_HULL_ID, AGGREGATOR_HULL_ID}),
        hulls_by_id={AGGREGATOR_HULL_ID: AGGREGATOR},
        eligible_engine_ids=frozenset({STARDRIVE_1_ENGINE_ID, TRANSWARP_ENGINE_ID}),
        eligible_beam_ids=frozenset({1}),
        eligible_torp_ids=frozenset({1}),
        base_dir=tmp_path,
    )

    def weight(hull, engine_id):
        return catalog.combo_probability_weight(
            combo_id=f"combo_{hull.id}_{engine_id}",
            hull=hull,
            engine=engines_by_id[engine_id],
            beam=None,
            torpedo=None,
            beam_count=0,
            launcher_count=0,
        )

    def build_prior(hull_id):
        return catalog.category_marginal_log_weight("carrier") + catalog.hull_marginal_log_weight(
            hull_id, hull_category="carrier"
        )

    assert weight(AGGREGATOR, TRANSWARP_ENGINE_ID) > weight(AGGREGATOR, STARDRIVE_1_ENGINE_ID)
    assert weight(super_star_destroyer, TRANSWARP_ENGINE_ID) < weight(
        super_star_destroyer, STARDRIVE_1_ENGINE_ID
    )
    for hull in (AGGREGATOR, super_star_destroyer):
        for engine_id in (STARDRIVE_1_ENGINE_ID, TRANSWARP_ENGINE_ID):
            fitting_weight = weight(hull, engine_id) - build_prior(hull.id)
            assert fitting_weight < 0
    assert weight(AGGREGATOR, TRANSWARP_ENGINE_ID) - build_prior(AGGREGATOR_HULL_ID) == (
        weight(super_star_destroyer, STARDRIVE_1_ENGINE_ID)
        - build_prior(SUPER_STAR_DESTROYER_HULL_ID)
    )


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
