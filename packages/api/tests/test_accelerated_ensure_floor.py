"""Regression: accelerated-start ensure floor (game 680224 shape).

Mid-accelerated games often store the first reliable scoreboard turn N and later
turns while omitting unreliable turns 1..N-1 for a perspective (or leaving a
hole such as turn 1 present and turn 2 missing). Scores/fleet ensure must not
walk into those turns, and fleet gap-fill must start at N.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import api.analytics.military_score_inference.prior_turn_fleet_torp_overlay as torp_overlay_module
import pytest
from api.analytics.export_dependency_walk import walk_dependency_tree
from api.analytics.export_types import ExportScope
from api.analytics.fleet.chain import (
    _first_stored_rst_turn,
    _GapFillCoherence,
    _materialize_fleet_ledger_chain_for_player,
    get_or_materialize_fleet_ledger_for_player,
)
from api.analytics.fleet.compute_orchestration import _fleet_prior_turn
from api.analytics.fleet.compute_scope import fleet_compute_scope
from api.analytics.fleet.materialization_provenance import fleet_prior_ledger_at_n_minus_1
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.types import FleetEvidenceMark
from api.analytics.military_score_inference.prior_fleet_walk import prior_fleet_compute_scope
from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
    resolve_prior_turn_fleet_torp_overlay,
    schedule_background_prior_turn_fleet_warm,
)
from api.analytics.off_mode import off_mode_prior_relation
from api.concepts.accelerated_scoreboard import (
    accelerated_backfill_scoreboard_turns,
    accelerated_ensure_floor,
    prior_chain_turn,
)
from api.errors import ConflictError
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    enable_backfill_earlier_turns,
    export_chain_query_context,
)
from api_test_support.fleet_compute_services_helpers import fleet_turn_reads_over

from tests.scores_exports_helpers import first_player_id

REPO_ROOT = Path(__file__).resolve().parents[3]
GAME_680224_TURNS = REPO_ROOT / ".data" / "games" / "680224" / "2" / "turns"


def _turn_at(sample_turn, turn_number: int, *, acceleratedturns: int = 3):
    return replace(
        sample_turn,
        settings=replace(
            sample_turn.settings,
            turn=turn_number,
            acceleratedturns=acceleratedturns,
        ),
        game=replace(sample_turn.game, turn=turn_number),
    )


def _680224_shaped_store(sample_turn) -> dict[int, object]:
    """Stored turns shaped like mid-accel game 680224: {1, 3, 4}, hole at 2."""
    return {
        1: _turn_at(sample_turn, 1),
        3: _turn_at(sample_turn, 3),
        4: _turn_at(sample_turn, 4),
    }


def test_accelerated_ensure_floor(sample_turn):
    normal = replace(sample_turn.settings, acceleratedturns=0)
    assert accelerated_ensure_floor(normal, 5) == 1
    assert accelerated_ensure_floor(normal, 1) == 1
    # Call-site patterns: turn == floor (baseline), dep < floor
    assert 1 == accelerated_ensure_floor(normal, 1)
    assert 0 < accelerated_ensure_floor(normal, 5)
    assert not (1 < accelerated_ensure_floor(normal, 5))

    accel = replace(sample_turn.settings, acceleratedturns=3)
    assert accelerated_ensure_floor(accel, 2) == 1
    assert accelerated_ensure_floor(accel, 3) == 3
    assert accelerated_ensure_floor(accel, 4) == 3
    assert accelerated_ensure_floor(accel, 1) == 1
    assert 1 == accelerated_ensure_floor(accel, 1)
    assert 3 == accelerated_ensure_floor(accel, 3)
    assert 4 != accelerated_ensure_floor(accel, 4)
    assert 2 < accelerated_ensure_floor(accel, 4)
    assert not (2 < accelerated_ensure_floor(accel, 2))
    assert not (3 < accelerated_ensure_floor(accel, 4))


ACCELERATED_N = 4


@pytest.mark.parametrize(
    ("acceleratedturns", "turn", "expected_prior"),
    [
        (0, 1, None),
        (0, 2, 1),
        (0, ACCELERATED_N - 1, ACCELERATED_N - 2),
        (0, ACCELERATED_N, ACCELERATED_N - 1),
        (0, ACCELERATED_N + 1, ACCELERATED_N),
        (ACCELERATED_N, 1, None),
        (ACCELERATED_N, 2, 1),
        (ACCELERATED_N, ACCELERATED_N - 1, ACCELERATED_N - 2),
        (ACCELERATED_N, ACCELERATED_N, None),
        (ACCELERATED_N, ACCELERATED_N + 1, ACCELERATED_N),
    ],
)
def test_prior_chain_turn(sample_turn, acceleratedturns, turn, expected_prior):
    settings = replace(sample_turn.settings, acceleratedturns=acceleratedturns)
    assert prior_chain_turn(settings, turn) == expected_prior


@pytest.mark.parametrize(
    ("acceleratedturns", "turn", "is_backfill_turn"),
    [
        (0, 1, False),
        (0, 2, False),
        (0, ACCELERATED_N - 1, False),
        (0, ACCELERATED_N, False),
        (0, ACCELERATED_N + 1, False),
        (ACCELERATED_N, 1, False),
        (ACCELERATED_N, 2, True),
        (ACCELERATED_N, ACCELERATED_N - 1, True),
        (ACCELERATED_N, ACCELERATED_N, False),
        (ACCELERATED_N, ACCELERATED_N + 1, False),
    ],
)
def test_accelerated_backfill_scoreboard_turns(
    sample_turn, acceleratedturns, turn, is_backfill_turn
):
    settings = replace(sample_turn.settings, acceleratedturns=acceleratedturns)
    assert (turn in accelerated_backfill_scoreboard_turns(settings)) is is_backfill_turn


def _prior_fleet_compute_scope_has_no_prior(settings, turn: int) -> bool:
    return (
        prior_fleet_compute_scope(
            game_id=1, perspective=1, turn=turn, player_id=1, settings=settings
        )
        is None
    )


def _fleet_prior_turn_has_no_prior(settings, turn: int) -> bool:
    scope = fleet_compute_scope(game_id=1, perspective=1, turn=turn, player_id=1)
    return _fleet_prior_turn(scope, settings=settings) is None


def _fleet_prior_ledger_is_the_baseline(settings, turn: int) -> bool:
    return fleet_prior_ledger_at_n_minus_1(
        materialize_turn=turn, settings=settings, prior_is_ensure_final=False
    )


def _off_mode_stops_before_loading_the_prior(settings, turn: int) -> bool:
    prior_loads: list[int] = []
    off_mode_prior_relation(
        turn_number=turn,
        settings=settings,
        load_prior_turn=lambda: prior_loads.append(turn - 1),
        prior_ledger=None,
        mark=FleetEvidenceMark(evidence_generation=1),
    )
    return not prior_loads


def _torp_overlay_is_not_applicable(settings, turn: int) -> bool:
    turn_info = SimpleNamespace(settings=replace(settings, turn=turn))
    resolution = resolve_prior_turn_fleet_torp_overlay(
        turn=turn_info, player_id=1, load_turn=lambda _turn: None, export_services=None
    )
    return resolution.input_status == "not_applicable"


def _torp_warm_skips_before_resolving_services(settings, turn: int, monkeypatch) -> bool:
    service_lookups: list[int] = []

    def record_service_lookup(**_kwargs):
        service_lookups.append(turn)

    monkeypatch.setattr(torp_overlay_module, "_resolve_fleet_services", record_service_lookup)
    query_context = SimpleNamespace(
        ambient_turn=turn,
        load_turn=lambda _turn: SimpleNamespace(settings=replace(settings, turn=turn)),
        export_services={},
    )
    schedule_background_prior_turn_fleet_warm(query_context=query_context, player_ids=(1,))
    return not service_lookups


def _old_has_no_prior_by_less_or_equal(settings, turn: int) -> bool:
    return turn <= accelerated_ensure_floor(settings, turn)


def _old_is_baseline_by_equality(settings, turn: int) -> bool:
    return turn == accelerated_ensure_floor(settings, turn)


def _old_has_no_prior_by_prior_below_floor(settings, turn: int) -> bool:
    return turn - 1 < accelerated_ensure_floor(settings, turn)


@pytest.mark.parametrize("acceleratedturns", [0, ACCELERATED_N])
@pytest.mark.parametrize("turn", range(1, ACCELERATED_N + 3))
@pytest.mark.parametrize(
    ("folded_caller", "old_expression"),
    [
        (_prior_fleet_compute_scope_has_no_prior, _old_has_no_prior_by_less_or_equal),
        (_fleet_prior_turn_has_no_prior, _old_has_no_prior_by_less_or_equal),
        (_fleet_prior_ledger_is_the_baseline, _old_is_baseline_by_equality),
        (_off_mode_stops_before_loading_the_prior, _old_has_no_prior_by_prior_below_floor),
        (_torp_overlay_is_not_applicable, _old_has_no_prior_by_prior_below_floor),
    ],
)
def test_folded_caller_matches_its_old_floor_expression(
    sample_turn, acceleratedturns, turn, folded_caller, old_expression
):
    settings = replace(sample_turn.settings, acceleratedturns=acceleratedturns)
    assert folded_caller(settings, turn) is old_expression(settings, turn)
    assert folded_caller(settings, turn) is (prior_chain_turn(settings, turn) is None)


@pytest.mark.parametrize("acceleratedturns", [0, ACCELERATED_N])
@pytest.mark.parametrize("turn", range(1, ACCELERATED_N + 3))
def test_torp_warm_matches_its_old_floor_expression(
    sample_turn, acceleratedturns, turn, monkeypatch
):
    settings = replace(sample_turn.settings, acceleratedturns=acceleratedturns)
    skips = _torp_warm_skips_before_resolving_services(settings, turn, monkeypatch)
    assert skips is _old_has_no_prior_by_prior_below_floor(settings, turn)
    assert skips is (prior_chain_turn(settings, turn) is None)


def test_scores_ensure_walk_skips_missing_turn_below_accelerated_floor(sample_turn):
    """scores@4 must not fail with turn_not_stored when turn 2 is absent (680224)."""
    stored = _680224_shaped_store(sample_turn)
    turn4 = stored[4]
    player_id = first_player_id(sample_turn)
    ctx = export_chain_query_context(turn4, stored_turns=stored)
    enable_backfill_earlier_turns(ctx)
    scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=4,
        player_id=player_id,
    )

    walk = walk_dependency_tree(
        ctx,
        "scores",
        scope,
        visiting=set(),
        force_root=True,
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )

    assert walk.turn_unavailable is None
    pending_turns = {(pending.analytic_id, pending.scope.turn) for pending in walk.pending_ensure}
    assert ("scores", 4) in pending_turns
    assert ("fleet", 3) in pending_turns
    assert ("scores", 3) not in pending_turns
    assert ("fleet", 2) not in pending_turns
    assert ("fleet", 1) not in pending_turns


def test_scores_ensure_walk_at_first_reliable_turn_skips_prior_fleet(sample_turn):
    stored = _680224_shaped_store(sample_turn)
    turn3 = stored[3]
    player_id = first_player_id(sample_turn)
    ctx = export_chain_query_context(turn3, stored_turns=stored)
    scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=3,
        player_id=player_id,
    )

    walk = walk_dependency_tree(
        ctx,
        "scores",
        scope,
        visiting=set(),
        force_root=True,
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )

    assert walk.turn_unavailable is None
    pending_turns = {(pending.analytic_id, pending.scope.turn) for pending in walk.pending_ensure}
    assert ("scores", 3) in pending_turns
    assert ("fleet", 2) not in pending_turns


def test_fleet_seed_chain_starts_at_accelerated_floor_with_turn_two_hole(sample_turn):
    """Multi-turn seed helper (not production leaf) starts at accelerated floor."""
    stored = _680224_shaped_store(sample_turn)
    turn4 = stored[4]
    player_id = first_player_id(sample_turn)

    def load_turn(turn_number: int):
        return stored.get(turn_number)

    assert _first_stored_rst_turn(load_turn, 4) == 1
    assert _first_stored_rst_turn(load_turn, 4, min_turn=3) == 3

    persistence = FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))
    coherence = _GapFillCoherence(
        persistence,
        turn4.game.id,
        turn4.player.id,
        player_id,
        persistence.player_invalidation_generation(turn4.game.id, turn4.player.id, player_id),
    )
    persisted = _materialize_fleet_ledger_chain_for_player(
        persistence,
        turn4.game.id,
        turn4.player.id,
        player_id,
        turn4,
        turns=fleet_turn_reads_over(load_turn),
        inference_materialization=None,
        coherence=coherence,
        turn_context_cache={},
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )

    assert persisted.ledger.player_id == player_id
    assert persistence.get_ledger(turn4.game.id, turn4.player.id, 4, player_id) is not None
    assert persistence.get_ledger(turn4.game.id, turn4.player.id, 3, player_id) is not None
    assert persistence.get_ledger(turn4.game.id, turn4.player.id, 2, player_id) is None
    assert persistence.get_ledger(turn4.game.id, turn4.player.id, 1, player_id) is None

    floor_ledger = persistence.get_ledger(turn4.game.id, turn4.player.id, 3, player_id)
    assert floor_ledger is not None
    assert floor_ledger.provenance.prior_ledger_at_n_minus_1 is True


def test_leaf_materialize_rejects_multi_turn_gap_at_accelerated_floor(sample_turn):
    """Leaf is single-turn: missing final prior raises (ensure owns multi-turn)."""
    stored = _680224_shaped_store(sample_turn)
    turn4 = stored[4]
    player_id = first_player_id(sample_turn)

    persistence = FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))
    with pytest.raises(ConflictError, match="requires a final prior ledger"):
        get_or_materialize_fleet_ledger_for_player(
            persistence,
            turn4.game.id,
            turn4.player.id,
            player_id,
            turn4,
            turns=fleet_turn_reads_over(stored.get),
            inference_materialization=None,
            query_context=None,
            scope_views=PROCESS_SCOPE_NODE_VIEWS,
        )


def test_prior_fleet_torp_overlay_not_applicable_at_first_reliable_turn(sample_turn):
    turn3 = _turn_at(sample_turn, 3)
    resolution = resolve_prior_turn_fleet_torp_overlay(
        turn=turn3,
        player_id=first_player_id(sample_turn),
        load_turn=lambda n: turn3 if n == 3 else None,
        export_services=None,
    )
    assert resolution.input_status == "not_applicable"
    assert resolution.overlay is None


@pytest.mark.skipif(
    not GAME_680224_TURNS.joinpath("4.json").is_file(),
    reason="local .data/games/680224 only",
)
def test_680224_local_store_missing_turn_two():
    """Sanity-check the real local corpus still matches the regression shape."""
    stored = sorted(int(path.stem) for path in GAME_680224_TURNS.glob("*.json"))
    assert 2 not in stored
    assert 3 in stored
    assert 4 in stored
