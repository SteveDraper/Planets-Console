"""Tests for inference hull catalog master catalogs and per-player masks."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.fleet.fleet_table_stream_registry import get_fleet_table_stream_registry
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.military_score_inference.hull_catalog_mask import (
    additions_for_enabled_settings,
    default_enabled_hull_ids_for_player,
    master_hull_ids_for_race,
    resolve_hull_catalog_mask,
    standard_settings_adjusted_basehulls,
    swaps_for_enabled_settings,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_registry import (
    get_inference_table_stream_registry,
)
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.scores.compute_orchestration import SCORES_PERSISTENCE_POLICY
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.exports import EXPORT_CATALOG as SCORES_EXPORT_CATALOG
from api.analytics.scores.hull_mask_overrides import HullMaskOverrides
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute import ComputeScope
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.serialization.turn import turn_info_from_json
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.stack import build_service_stack
from api.storage.memory_asset import MemoryAssetBackend

from tests.compute_orchestrator_fixtures import BACKGROUND_LANE_WAIT_SECONDS
from tests.fleet_fixtures import final_fleet_ledger
from tests.on_walk_helpers import fleet_persistence
from tests.on_walk_live_helpers import attach_stream
from tests.scores_exports_helpers import (
    cached_inference_row,
    hull_catalog_mask_branch,
    inference_solution,
    override_unlike_the_default_mask,
    schedule_row_with_ladder,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
P5_TURN6_PATH = REPO_ROOT / ".data" / "games" / "628580" / "5" / "turns" / "6.json"
_FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "inference_corpus" / "628580"
FIXTURE_TURN3_PATH = _FIXTURE_ROOT / "1" / "turns" / "3.json"
FIXTURE_INFO_PATH = _FIXTURE_ROOT / "info.json"


def _load_standard_fixture_turn():
    settings_defaults = json.loads(FIXTURE_INFO_PATH.read_text())["settings"]
    return turn_info_from_json(
        json.loads(FIXTURE_TURN3_PATH.read_text()),
        settings_defaults=settings_defaults,
    )


def test_swaps_for_enabled_settings_are_fixed_pairs_not_parentid_walk():
    turn = _load_standard_fixture_turn()
    race = next(entry for entry in turn.races if entry.id == 10)
    from api.analytics.military_score_inference.inference_turn_lookup import parse_component_id_csv

    base_hull_ids = parse_component_id_csv(race.basehulls)
    swaps = swaps_for_enabled_settings(
        settings=turn.settings,
        base_hull_ids=base_hull_ids,
    )
    assert swaps == [(90, 1090)]


def test_standard_settings_rebel_keeps_falcon_and_swaps_only_sage():
    turn = _load_standard_fixture_turn()
    race = next(entry for entry in turn.races if entry.id == 10)
    catalog_ids = frozenset(hull.id for hull in turn.hulls)
    adjusted = standard_settings_adjusted_basehulls(
        race_id=10,
        race_basehulls_csv=race.basehulls,
        race_hulls_csv=race.hulls,
        catalog_ids=catalog_ids,
        settings=turn.settings,
    )
    assert 87 in adjusted
    assert 1087 not in adjusted
    assert 1090 in adjusted
    assert 90 not in adjusted
    assert 88 in adjusted
    assert 1088 not in adjusted


EMPIRE_BASEHULLS_CSV = "14,15,16,17,18,68,69,70,71,72,73,74,75,76,77,104,105"
EMPIRE_HULLS_CSV = EMPIRE_BASEHULLS_CSV + ",97,122,123,1068,1071,1073,1074,1076,2071,2076"


def _empire_adjusted_basehulls(*, empirehasaggregator: bool, catalog_ids: frozenset[int]):
    turn = _load_standard_fixture_turn()
    settings = replace(turn.settings, empirehasaggregator=empirehasaggregator)
    return standard_settings_adjusted_basehulls(
        race_id=8,
        race_basehulls_csv=EMPIRE_BASEHULLS_CSV,
        race_hulls_csv=EMPIRE_HULLS_CSV,
        catalog_ids=catalog_ids,
        settings=settings,
    )


def test_empire_has_aggregator_adds_the_aggregator_to_empire_basehulls():
    catalog_ids = frozenset(range(1, 3000))
    assert 123 in _empire_adjusted_basehulls(empirehasaggregator=True, catalog_ids=catalog_ids)
    assert 123 not in _empire_adjusted_basehulls(empirehasaggregator=False, catalog_ids=catalog_ids)


def test_empire_aggregator_addition_needs_the_hull_in_the_turn_catalog():
    catalog_ids = frozenset(range(1, 3000)) - {123}
    assert 123 not in _empire_adjusted_basehulls(empirehasaggregator=True, catalog_ids=catalog_ids)


def test_setting_additions_apply_only_to_their_race():
    turn = _load_standard_fixture_turn()
    settings = replace(turn.settings, empirehasaggregator=True, birdshaveenlighten=True)
    assert additions_for_enabled_settings(settings=settings, race_id=8) == {123}
    assert additions_for_enabled_settings(settings=settings, race_id=3) == {106}
    assert additions_for_enabled_settings(settings=settings, race_id=5) == frozenset()


def test_master_hull_ids_intersects_turn_catalog(sample_turn):
    race_with_hulls = next(
        race for race in sample_turn.races if master_hull_ids_for_race(sample_turn, race.id)
    )
    master = master_hull_ids_for_race(sample_turn, race_with_hulls.id)
    catalog = {hull.id for hull in sample_turn.hulls}
    assert master <= catalog


def test_standard_default_uses_settings_adjusted_basehulls_not_loaded_racehulls(sample_turn):
    other_player_id = next(
        player.id for player in sample_turn.players if player.id != sample_turn.player.id
    )
    enabled = default_enabled_hull_ids_for_player(sample_turn, other_player_id)
    assert enabled
    assert enabled != frozenset(sample_turn.racehulls)


def test_loaded_perspective_player_uses_turn_racehulls(sample_turn):
    enabled = default_enabled_hull_ids_for_player(sample_turn, sample_turn.player.id)
    catalog = {hull.id for hull in sample_turn.hulls}
    assert enabled == frozenset(sample_turn.racehulls) & catalog


def test_user_override_intersects_master(sample_turn):
    player_id = sample_turn.players[0].id
    resolved = resolve_hull_catalog_mask(
        sample_turn,
        player_id,
        user_enabled_hull_ids=frozenset({99999}),
    )
    assert 99999 not in resolved.effective_enabled_hull_ids
    assert resolved.user_enabled_hull_ids == frozenset({99999})
    assert resolved.has_user_override is True


def test_effective_mask_resolves_under_the_current_stored_override(sample_turn):
    backend = MemoryAssetBackend(initial={})
    overrides = HullMaskOverrides(backend, stored_rows=InferenceRowPersistenceService(backend))
    game_id = 628580
    player_id = sample_turn.players[0].id
    default = overrides.effective_mask(sample_turn, game_id, player_id)
    subset = frozenset(sorted(default.master_hull_ids)[:2])

    overrides.change(game_id, player_id, subset)
    masked = overrides.effective_mask(sample_turn, game_id, player_id)
    overrides.change(game_id, player_id, None)
    reset = overrides.effective_mask(sample_turn, game_id, player_id)

    assert default.user_enabled_hull_ids is None
    assert masked.user_enabled_hull_ids == subset
    assert masked.effective_enabled_hull_ids == subset
    assert reset == default


def _fixture_backend_with_turn3() -> tuple[MemoryAssetBackend, int, int, int, int]:
    """Memory backend holding the corpus game info and turn 3 of perspective 1."""
    backend = MemoryAssetBackend(initial={})
    game_id = 628580
    perspective = 1
    turn_number = 3
    backend.put(f"games/{game_id}/info", json.loads(FIXTURE_INFO_PATH.read_text()))
    turn_json = _store_fixture_turn(backend, game_id, perspective, turn_number)
    player_id = turn_json["scores"][0]["ownerid"]
    return backend, game_id, perspective, turn_number, player_id


def _store_fixture_turn(
    backend: MemoryAssetBackend, game_id: int, perspective: int, turn_number: int
) -> dict:
    """Store the corpus turn 3 document as ``turn_number`` of ``perspective``.

    The scores epoch and the fleet ledger callback read a stored turn's settings.
    """
    turn_json = json.loads(FIXTURE_TURN3_PATH.read_text())
    turn_json["settings"]["turn"] = turn_number
    turn_json["game"]["turn"] = turn_number
    backend.put(f"games/{game_id}/{perspective}/turns/{turn_number}", turn_json)
    return turn_json


def test_each_service_stack_owns_one_hull_mask_store():
    backend, game_id, perspective, turn_number, player_id = _fixture_backend_with_turn3()
    analytics = build_service_stack(backend).analytics
    other_stack_analytics = build_service_stack(backend).analytics
    ctx = analytics.export_query_context(game_id, perspective, turn_number)
    overrides = resolve_scores_services(ctx).mask_overrides
    initial = analytics.get_inference_hull_catalog_mask(
        game_id, perspective, turn_number, player_id
    )
    subset = sorted(entry["hullId"] for entry in initial["masterCatalog"])[:2]

    analytics.put_inference_hull_catalog_mask(game_id, perspective, turn_number, player_id, subset)

    assert overrides.revision(game_id, player_id) == 1
    seen = analytics.get_inference_hull_catalog_mask(game_id, perspective, turn_number, player_id)
    assert seen["userEnabledHullIds"] == subset
    other_ctx = other_stack_analytics.export_query_context(game_id, perspective, turn_number)
    assert resolve_scores_services(other_ctx).mask_overrides is not overrides

    analytics.reset_inference_hull_catalog_mask(game_id, perspective, turn_number, player_id)

    assert overrides.revision(game_id, player_id) == 2
    seen = analytics.get_inference_hull_catalog_mask(game_id, perspective, turn_number, player_id)
    assert seen["hasUserOverride"] is False


def test_a_mask_change_through_the_stack_moves_the_scores_epoch_its_bundles_read():
    backend, game_id, perspective, turn_number, player_id = _fixture_backend_with_turn3()
    analytics = build_service_stack(backend).analytics
    ctx = analytics.export_query_context(game_id, perspective, turn_number)
    scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=game_id,
        perspective=perspective + 1,
        turn=turn_number + 4,
        player_id=player_id,
    )
    _store_fixture_turn(backend, game_id, scope.perspective, scope.turn)
    before = SCORES_PERSISTENCE_POLICY.invalidation_generation(ctx, scope)
    initial = analytics.get_inference_hull_catalog_mask(
        game_id, perspective, turn_number, player_id
    )
    subset = sorted(entry["hullId"] for entry in initial["masterCatalog"])[:2]

    analytics.put_inference_hull_catalog_mask(game_id, perspective, turn_number, player_id, subset)

    assert SCORES_PERSISTENCE_POLICY.invalidation_generation(ctx, scope) == before + 1


def test_a_mask_save_and_reset_through_the_stack_delete_the_players_rows_everywhere():
    backend, game_id, perspective, turn_number, player_id = _fixture_backend_with_turn3()
    analytics = build_service_stack(backend).analytics
    rows = InferenceRowPersistenceService(backend)
    other_player_id = player_id + 1
    stored = ((perspective, turn_number, player_id), (perspective, turn_number + 2, player_id))
    stored += (
        (perspective + 1, turn_number, player_id),
        (perspective, turn_number, other_player_id),
    )
    for row_perspective, host_turn, row_player_id in stored:
        _store_fixture_turn(backend, game_id, row_perspective, host_turn)
        rows.put_row_without_notify(
            game_id, row_perspective, host_turn, row_player_id, cached_inference_row()
        )
    initial = analytics.get_inference_hull_catalog_mask(
        game_id, perspective, turn_number, player_id
    )
    subset = sorted(entry["hullId"] for entry in initial["masterCatalog"])[:2]

    analytics.put_inference_hull_catalog_mask(game_id, perspective, turn_number, player_id, subset)

    assert rows.get_row(game_id, perspective, turn_number + 2, player_id) is None
    assert rows.get_row(game_id, perspective + 1, turn_number, player_id) is None
    assert rows.get_row(game_id, perspective, turn_number, player_id) is None
    assert rows.get_row(game_id, perspective, turn_number, other_player_id) is not None

    _store_fixture_turn(backend, game_id, perspective + 1, turn_number + 5)
    rows.put_row_without_notify(
        game_id, perspective + 1, turn_number + 5, player_id, cached_inference_row()
    )
    analytics.reset_inference_hull_catalog_mask(game_id, perspective, turn_number, player_id)

    assert rows.get_row(game_id, perspective + 1, turn_number + 5, player_id) is None
    assert rows.get_row(game_id, perspective, turn_number, other_player_id) is not None


@pytest.mark.usefixtures("no_live_streams")
def test_a_mask_save_bumps_another_perspective_from_its_earliest_swept_turn_and_wakes_it():
    """Fleet ledgers there stop being final from the earliest swept turn; its open rows wake.

    The ledgers are stored before the rows, since a fleet@(N-1) ledger persist
    deletes the scores@N row, and the lane is drained so the re-admits those
    persists post do not reach the streams.
    """
    orchestrator = get_compute_orchestrator(
        worker_pool=reset_compute_worker_pool_for_tests(worker_count=0)
    )
    backend, game_id, perspective, turn_number, player_id = _fixture_backend_with_turn3()
    analytics = build_service_stack(backend).analytics
    other_perspective = perspective + 1
    swept_turns = (turn_number + 2, turn_number + 5)
    fleet = fleet_persistence(analytics.export_query_context(game_id, perspective, turn_number))
    ledger_turns = (swept_turns[0] - 1, swept_turns[0], swept_turns[1])
    for ledger_turn in ledger_turns:
        _store_fixture_turn(backend, game_id, other_perspective, ledger_turn)
        fleet.put_ledger(
            game_id, other_perspective, ledger_turn, player_id, final_fleet_ledger(player_id)
        )
    rows = InferenceRowPersistenceService(backend)
    for host_turn in swept_turns:
        rows.put_row_without_notify(
            game_id, other_perspective, host_turn, player_id, cached_inference_row()
        )
    assert orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)
    assert all(
        fleet.has_final_ledger(game_id, other_perspective, ledger_turn, player_id)
        for ledger_turn in ledger_turns
    )
    stream_turn = swept_turns[0] + 1
    streams = [
        attach_stream(registry, scope, None, None, [player_id])
        for registry, scope in (
            (
                get_inference_table_stream_registry(),
                InferenceStreamScope(game_id, other_perspective, stream_turn),
            ),
            (
                get_fleet_table_stream_registry(),
                FleetTableStreamScope(game_id, other_perspective, stream_turn),
            ),
        )
    ]
    initial = analytics.get_inference_hull_catalog_mask(
        game_id, perspective, turn_number, player_id
    )
    subset = sorted(entry["hullId"] for entry in initial["masterCatalog"])[:2]

    analytics.put_inference_hull_catalog_mask(game_id, perspective, turn_number, player_id, subset)
    assert orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)

    assert [
        fleet.has_final_ledger(game_id, other_perspective, ledger_turn, player_id)
        for ledger_turn in ledger_turns
    ] == [True, False, False]
    assert [stream.rescheduled_player_ids for stream in streams] == [[player_id], [player_id]]


def _old_mask_solution_row() -> PersistedInferenceRow:
    return PersistedInferenceRow(
        status=STATUS_EXACT,
        summary="old mask",
        solution_count=1,
        is_complete=True,
        solutions=[{"objectiveValue": 40, "actions": [], "shipBuilds": []}],
    )


def _save_a_mask_unlike_the_default(analytics, game_id, perspective, turn, player_id):
    override = override_unlike_the_default_mask(turn, player_id)
    analytics.put_inference_hull_catalog_mask(
        game_id, perspective, turn.settings.turn, player_id, sorted(override)
    )
    return override


@pytest.mark.usefixtures("no_live_streams", "no_scores_row_runs")
def test_an_export_read_before_the_next_claim_shows_no_old_ladder_beside_the_new_mask():
    """The export context read the old ladder before the save; its memo is re-checked."""
    get_compute_orchestrator(worker_pool=reset_compute_worker_pool_for_tests(worker_count=0))
    backend, game_id, perspective, turn_number, player_id = _fixture_backend_with_turn3()
    analytics = build_service_stack(backend).analytics
    ctx = analytics.export_query_context(game_id, perspective, turn_number)
    turn = ctx.load_turn(turn_number)
    schedule_row_with_ladder(
        resolve_scores_services(ctx).scheduler,
        turn,
        player_id,
        merged_solutions=[inference_solution(objective_value=40)],
        game_id=game_id,
    )
    scope = ExportScope(game_id, perspective, turn_number, player_id)
    before = SCORES_EXPORT_CATALOG.materialize_export_tree(ctx, scope)
    assert before["meta"]["solutionsHeld"] == 1

    override = _save_a_mask_unlike_the_default(analytics, game_id, perspective, turn, player_id)
    after = SCORES_EXPORT_CATALOG.materialize_export_tree(ctx, scope)

    assert after["meta"]["searchStatus"] == "in_progress"
    assert after["solutions"] == []
    assert "tierEmissions" not in after
    assert after["hullCatalogMask"] == hull_catalog_mask_branch(turn, player_id, override)


@pytest.mark.usefixtures("no_live_streams")
def test_a_hatch_read_after_a_mask_save_serves_no_old_mask_row():
    """The MCP hatch read path: a final old-mask row is swept, so the read needs ensure."""
    get_compute_orchestrator(worker_pool=reset_compute_worker_pool_for_tests(worker_count=0))
    backend, game_id, perspective, turn_number, player_id = _fixture_backend_with_turn3()
    analytics = build_service_stack(backend).analytics
    InferenceRowPersistenceService(backend).put_row_without_notify(
        game_id, perspective, turn_number, player_id, _old_mask_solution_row()
    )
    ctx = analytics.export_query_context(game_id, perspective, turn_number)
    paths = ["$.solutions", "$.hullCatalogMask"]
    before = ctx.hatch_read(SCORES_ANALYTIC_ID, paths, {"player_id": player_id})
    assert before.status == "ok"
    assert len(before.paths["$.solutions"].value) == 1

    _save_a_mask_unlike_the_default(
        analytics, game_id, perspective, ctx.load_turn(turn_number), player_id
    )
    after = ctx.hatch_read(SCORES_ANALYTIC_ID, paths, {"player_id": player_id})

    assert after.status == "unavailable"
    assert after.reason == "needs_ensure"


@pytest.mark.skipif(not P5_TURN6_PATH.is_file(), reason="local store only")
def test_hull_catalog_service_put_and_reset_round_trip():
    backend = MemoryAssetBackend(initial={})
    analytics = build_service_stack(backend).analytics

    game_id = 628580
    perspective = 5
    turn_number = 6
    player_id = 5
    with open(REPO_ROOT / ".data" / "games" / "628580" / "info.json") as handle:
        backend.put(f"games/{game_id}/info", json.load(handle))
    with open(P5_TURN6_PATH) as handle:
        backend.put(
            f"games/{game_id}/{perspective}/turns/{turn_number}",
            json.load(handle),
        )

    initial = analytics.get_inference_hull_catalog_mask(
        game_id, perspective, turn_number, player_id
    )
    master_ids = {entry["hullId"] for entry in initial["masterCatalog"]}
    assert master_ids

    subset = sorted(master_ids)[:2]
    updated = analytics.put_inference_hull_catalog_mask(
        game_id, perspective, turn_number, player_id, subset
    )
    assert updated["hasUserOverride"] is True
    assert updated["effectiveEnabledHullIds"] == subset

    reset = analytics.reset_inference_hull_catalog_mask(
        game_id, perspective, turn_number, player_id
    )
    assert reset["hasUserOverride"] is False
    assert reset["effectiveEnabledHullIds"] == initial["defaultEnabledHullIds"]
