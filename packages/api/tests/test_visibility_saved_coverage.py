"""Viewing Visibility saves a turn's coverage once and reuses it until the turn is replaced.

Runs the real service stack and orchestrator over a memory backend.
"""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest
from api.analytics.visibility import compute_orchestration, serialization
from api.analytics.visibility.compute_orchestration import (
    VISIBILITY_COVERAGE_STEP,
    VisibilityPersistencePolicy,
)
from api.analytics.visibility.constants import ANALYTIC_ID, COVERAGE_ALGORITHM_VERSION
from api.analytics.visibility.persistence import (
    VisibilityCoverageMissingError,
    VisibilityPersistenceService,
)
from api.analytics.visibility.types import SINGLE_TURN_COVERAGE
from api.compute.registry import COMPUTE_REGISTRY
from api.compute.runtime import get_compute_orchestrator
from api.compute.scope import ComputeScope
from api.concepts.visibility_coverage import VisibilityRegionKind
from api.services import turn_analytic_service
from api.services.turn_load_service import TurnLoadService

from tests.turn_stored_harness_helpers import (
    GAME_ID,
    PERSPECTIVE,
    StoredGame,
    TurnSource,
    build_stored_game,
)

TURN = 5


@pytest.fixture
def game(sample_turn, monkeypatch) -> StoredGame:
    game = build_stored_game(TurnSource(sample_turn), monkeypatch)
    game.store_turns([TURN])
    return game


@pytest.fixture
def calculated_planet_counts(monkeypatch) -> list[int]:
    """The planet count of the turn behind each coverage calculation, in order."""
    counts: list[int] = []
    real_build = compute_orchestration.build_turn_coverage

    def build(turn, turn_number):
        counts.append(len(turn.planets))
        return real_build(turn, turn_number)

    monkeypatch.setattr(compute_orchestration, "build_turn_coverage", build)
    return counts


def _view(game: StoredGame, turn: int = TURN) -> dict:
    return game.stack.analytics.get_turn_analytics(GAME_ID, PERSPECTIVE, turn, ANALYTIC_ID)


def _coverage_key(turn: int = TURN) -> str:
    return VisibilityPersistenceService.coverage_key(
        SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, turn
    )


def _replace_turn(game: StoredGame) -> None:
    """Store turn ``TURN`` again without its planets, through the turn-stored hook."""
    game.turns.sample_turn = replace(game.turns.sample_turn, planets=[])
    game.forget_turns([TURN])
    game.store_turn_outside_any_root_plan(TURN)


def test_a_second_view_does_not_calculate_again(game, calculated_planet_counts):
    first = _view(game)
    second = _view(game)

    assert first["regionOverlays"]
    assert second == first
    assert len(calculated_planet_counts) == 1


def test_a_view_reads_no_other_turn(game, monkeypatch):
    read_turns: list[int] = []
    real_get_turn_info = TurnLoadService.get_turn_info

    def get_turn_info(self, game_id, perspective, turn_number):
        read_turns.append(turn_number)
        return real_get_turn_info(self, game_id, perspective, turn_number)

    monkeypatch.setattr(TurnLoadService, "get_turn_info", get_turn_info)

    assert _view(game)["regionOverlays"]
    assert set(read_turns) == {TURN}
    assert game.planets.fetches == []


def test_a_replaced_turn_is_calculated_again(game, calculated_planet_counts):
    before = _view(game)
    _replace_turn(game)
    after = _view(game)

    assert len(calculated_planet_counts) == 2
    assert calculated_planet_counts[1] == 0
    assert after != before


@pytest.mark.parametrize("has_saved_document", [True, False])
def test_a_turn_stored_during_the_calculation_discards_it(
    game, calculated_planet_counts, monkeypatch, has_saved_document
):
    if has_saved_document:
        _view(game)
        # Make the saved document stale, so the next view calculates over it.
        game.storage.put(f"{_coverage_key()}/algorithmVersion", COVERAGE_ALGORITHM_VERSION + 1)
        calculated_planet_counts.clear()
    real_persist = VisibilityPersistencePolicy.persist
    pending_replacements = [_replace_turn]

    def persist_after_a_turn_write(self, ctx, scope, result_wire):
        """Replace the turn after the orchestrator's own epoch check, once."""
        if pending_replacements:
            pending_replacements.pop()(game)
        real_persist(self, ctx, scope, result_wire)

    monkeypatch.setattr(VisibilityPersistencePolicy, "persist", persist_after_a_turn_write)

    shown = _view(game)

    assert len(calculated_planet_counts) == 2
    assert calculated_planet_counts[0] > 0
    assert calculated_planet_counts[1] == 0
    assert _view(game) == shown
    assert len(calculated_planet_counts) == 2


def test_the_job_carries_the_generation_from_before_its_turn_was_read(game):
    ctx = game.query_context(TURN)
    scope = ComputeScope(ANALYTIC_ID, GAME_ID, PERSPECTIVE, TURN)
    policy = COMPUTE_REGISTRY[ANALYTIC_ID].persistence_policy
    generation = policy.invalidation_generation(ctx, scope)
    real_load_turn = ctx.load_turn

    def load_turn_then_replace_it(turn_number):
        turn = real_load_turn(turn_number)
        _replace_turn(game)
        return turn

    ctx.load_turn = load_turn_then_replace_it

    job = compute_orchestration.build_visibility_coverage_job(scope, ctx=ctx)

    assert job.invalidation_generation == generation
    assert policy.invalidation_generation(ctx, scope) > generation


def test_a_version_change_calculates_again(game, calculated_planet_counts, monkeypatch):
    first = _view(game)
    monkeypatch.setattr(serialization, "COVERAGE_ALGORITHM_VERSION", COVERAGE_ALGORITHM_VERSION + 1)

    assert _view(game) == first
    assert _view(game) == first
    assert len(calculated_planet_counts) == 2


def test_a_document_saved_before_a_kind_was_added_is_calculated_again(
    game, calculated_planet_counts
):
    first = _view(game)
    document = copy.deepcopy(game.storage.get(_coverage_key()))
    document["algorithmVersion"] = COVERAGE_ALGORITHM_VERSION - 1
    for kind in ("wormhole-scan", "planet-scan"):
        del document["coverages"][kind]
    game.storage.put(_coverage_key(), document)

    assert _view(game) == first
    assert len(calculated_planet_counts) == 2
    assert set(game.storage.get(_coverage_key())["coverages"]) == set(VisibilityRegionKind)


def test_the_view_names_the_available_kinds_even_when_they_cover_nothing(game):
    view = _view(game)

    assert set(view["availableRegionKinds"]) == {
        "ship-scan",
        "active-sensor-sweep",
        "potential-sensor-sweep",
        "active-minefield-detect",
        "potential-minefield-detect",
        "wormhole-scan",
    }
    assert "wormhole-scan" not in {overlay["kind"] for overlay in view["regionOverlays"]}


def test_coverage_deleted_after_the_ensure_is_an_error_not_an_empty_map(game, monkeypatch):
    real_ensure = turn_analytic_service.ensure_table_map_compute

    def ensure_then_lose_coverage(*args):
        real_ensure(*args)
        game.storage.delete(_coverage_key())

    monkeypatch.setattr(
        turn_analytic_service, "ensure_table_map_compute", ensure_then_lose_coverage
    )

    with pytest.raises(VisibilityCoverageMissingError):
        _view(game)


def test_coverage_is_saved_under_the_requested_turn_when_the_document_names_another(game):
    ctx = game.query_context(TURN)
    turn = game.turns.turn_at(TURN + 4)
    ctx.load_turn = {TURN: turn}.get
    scope = ComputeScope(ANALYTIC_ID, GAME_ID, PERSPECTIVE, TURN)
    registration = COMPUTE_REGISTRY[ANALYTIC_ID]

    job = registration.build_step_job_wire[VISIBILITY_COVERAGE_STEP](scope, ctx=ctx)
    result = registration.run_step[VISIBILITY_COVERAGE_STEP](job)
    registration.persistence_policy.persist(ctx, scope, result.payload)

    assert registration.persistence_policy.is_satisfied(ctx, scope)
    assert game.storage.get(f"{_coverage_key()}/turn") == TURN


def test_a_finished_calculation_keeps_no_geometry_in_memory(game):
    _view(game)

    node = get_compute_orchestrator().peek_scope_view(
        ComputeScope(ANALYTIC_ID, GAME_ID, PERSPECTIVE, TURN)
    )

    assert node is not None
    assert node.result_wire == {}


def test_the_export_gives_counts_per_kind_and_no_geometry(game, calculated_planet_counts):
    overlays = {overlay["kind"]: overlay["geometry"] for overlay in _view(game)["regionOverlays"]}
    ctx = game.query_context(TURN)

    result = ctx.query(ANALYTIC_ID, ["$.meta", "$.regionKinds"])

    assert result.status == "ok"
    assert result.paths["$.meta"].value == {"hostTurn": TURN}
    region_kinds = result.paths["$.regionKinds"].value
    ship_scan = next(entry for entry in region_kinds if entry["kind"] == "ship-scan")
    assert ship_scan == {
        "kind": "ship-scan",
        "diskCount": len(overlays["ship-scan"]["disks"]),
        "patchCount": len(overlays["ship-scan"]["patches"]),
    }
    assert len(calculated_planet_counts) == 1


def test_an_export_query_calculates_coverage_that_is_not_saved(game, calculated_planet_counts):
    result = game.query_context(TURN).query(ANALYTIC_ID, ["$.meta.hostTurn"])

    assert result.paths["$.meta.hostTurn"].value == TURN
    assert len(calculated_planet_counts) == 1
    assert _view(game)["regionOverlays"]
    assert len(calculated_planet_counts) == 1
