"""A turn write during homeworld work leaves no aggregate built from the old turn."""

from __future__ import annotations

import threading
from dataclasses import replace

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.homeworld_locator import baseline_ensure, evidence_ensure
from api.analytics.homeworld_locator.baseline_ensure import read_homeworld_candidate_view
from api.analytics.homeworld_locator.compute_orchestration import (
    HomeworldLocatorPersistencePolicy,
)
from api.analytics.homeworld_locator.exports import materialize_homeworld_export_tree
from api.exceptions import DiscardedWorkRefused
from api.models.game import TurnInfo

from tests.test_homeworld_fleet_age_input import _turn_ladder
from tests.test_homeworld_fleet_age_stale import (
    GAME_ID,
    PERSPECTIVE,
    _ensure,
    _export_ctx,
    _is_current,
    _seeded,
    _stored,
)

# How long a paused delete waits for a write that a shared lock keeps out.
BLOCKED_WRITE_WAIT_SECONDS = 0.3


def _replacement(turn: TurnInfo) -> TurnInfo:
    return replace(turn, planets=turn.planets[:-1])


def _built_from(turn: TurnInfo) -> int:
    """The mark ``mark_source_turn`` leaves on an aggregate refined from ``turn``."""
    return len(turn.planets)


@pytest.fixture
def mark_source_turn(monkeypatch):
    """Mark each refined aggregate with the turn content it was built from."""
    real_step = evidence_ensure.compute_homeworld_evidence_refine_step

    def marked_step(services, *, turn, chain):
        step = real_step(services, turn=turn, chain=chain)
        return replace(
            step,
            aggregate=replace(
                step.aggregate, origin_distance_evidence_through_turn=_built_from(turn)
            ),
        )

    monkeypatch.setattr(evidence_ensure, "compute_homeworld_evidence_refine_step", marked_step)


def _run_once_before_persist(monkeypatch, action) -> None:
    """Run ``action`` after the orchestrator's epoch check, just before the first persist."""
    real_persist = HomeworldLocatorPersistencePolicy.persist
    pending = [action]

    def persist(self, ctx, scope, result_wire):
        if pending:
            return pending.pop()(lambda: real_persist(self, ctx, scope, result_wire))
        return real_persist(self, ctx, scope, result_wire)

    monkeypatch.setattr(HomeworldLocatorPersistencePolicy, "persist", persist)


@pytest.mark.usefixtures("mark_source_turn")
def test_a_turn_write_with_nothing_to_delete_still_discards_the_step_in_flight(monkeypatch):
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    old_turn = turns[3]

    def replace_turn_then(persist):
        turns[3] = _replacement(old_turn)
        assert persistence.invalidate_evidence_from_turn(GAME_ID, PERSPECTIVE, 3) == []
        return persist()

    _run_once_before_persist(monkeypatch, replace_turn_then)

    assert _ensure(export_services, turns, 3)
    assert _is_current(services, 3)
    assert _stored(persistence, 3).origin_distance_evidence_through_turn == _built_from(turns[3])
    assert _built_from(turns[3]) != _built_from(old_turn)


@pytest.mark.usefixtures("mark_source_turn")
def test_a_save_between_the_delete_and_the_bump_does_not_survive(monkeypatch):
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    persistence.put_evidence_aggregate(
        GAME_ID, PERSPECTIVE, replace(_stored(persistence, 2), turn=4)
    )
    deleted = threading.Event()
    save_attempted = threading.Event()
    storage = persistence._storage
    real_delete = storage.delete

    def delete_then_pause(key):
        real_delete(key)
        deleted.set()
        save_attempted.wait(BLOCKED_WRITE_WAIT_SECONDS)

    monkeypatch.setattr(storage, "delete", delete_then_pause)

    def replace_turn_and_persist_mid_delete(persist):
        turns[3] = _replacement(turns[3])
        invalidation = threading.Thread(
            target=persistence.invalidate_evidence_from_turn, args=(GAME_ID, PERSPECTIVE, 3)
        )
        invalidation.start()
        try:
            assert deleted.wait(5)
            return persist()
        finally:
            save_attempted.set()
            invalidation.join(5)

    _run_once_before_persist(monkeypatch, replace_turn_and_persist_mid_delete)

    assert _ensure(export_services, turns, 3)
    assert _is_current(services, 3)
    assert _stored(persistence, 3).origin_distance_evidence_through_turn == _built_from(turns[3])


def test_a_turn_write_during_a_floor_rewrite_requeues_the_refine_step(monkeypatch):
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    persistence.put_evidence_aggregate(
        GAME_ID, PERSPECTIVE, replace(_stored(persistence, 1), evidence_algorithm_version=0)
    )
    real_refine = evidence_ensure.refine_homeworld_evidence_aggregate
    refined_turns: list[int] = []

    def refine_during_turn_write(*args, **kwargs):
        refined_turns.append(kwargs["turn"].settings.turn)
        if refined_turns == [1]:
            persistence.invalidate_evidence_from_turn(GAME_ID, PERSPECTIVE, 3)
        return real_refine(*args, **kwargs)

    monkeypatch.setattr(
        evidence_ensure, "refine_homeworld_evidence_aggregate", refine_during_turn_write
    )

    assert _ensure(export_services, turns, 3)
    assert refined_turns == [1, 1, 3]
    assert _is_current(services, 1)


def test_a_recomputed_baseline_is_saved_once_and_refine_goes_on(monkeypatch):
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    state = persistence.get_game_state(GAME_ID)
    assert state is not None
    persistence.put_game_state(GAME_ID, replace(state, baseline_algorithm_version=0))
    saved_baseline_turns: list[int] = []
    real_put_baseline = persistence.put_baseline

    def put_baseline(game_id, perspective, saved_state, floor):
        saved_baseline_turns.append(saved_state.baseline_turn)
        real_put_baseline(game_id, perspective, saved_state, floor)

    monkeypatch.setattr(persistence, "put_baseline", put_baseline)

    assert _ensure(export_services, turns, 3)
    assert saved_baseline_turns == [1]
    assert all(_is_current(services, turn) for turn in (1, 2, 3))


def test_the_export_tree_saves_a_baseline_and_then_its_shell_evidence():
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    persistence.clear_baseline_for_recompute(GAME_ID, PERSPECTIVE)

    tree = materialize_homeworld_export_tree(
        _export_ctx(export_services, turns, 2),
        ExportScope(game_id=GAME_ID, perspective=PERSPECTIVE, turn=2),
    )

    assert tree["available"]
    assert _is_current(services, 1)
    assert _is_current(services, 2)


def test_a_save_under_a_moved_generation_is_refused_and_writes_nothing():
    turns = _turn_ladder()
    persistence, _, _ = _seeded(turns)
    state = persistence.get_game_state(GAME_ID)
    assert state is not None
    floor = _stored(persistence, 1)
    generation = persistence.invalidation_generation(GAME_ID, PERSPECTIVE)
    persistence.invalidate_evidence_from_turn(GAME_ID, PERSPECTIVE, 2)

    with pytest.raises(DiscardedWorkRefused):
        persistence.put_evidence_aggregate(
            GAME_ID, PERSPECTIVE, replace(floor, turn=2), expected_generation=generation
        )
    with pytest.raises(DiscardedWorkRefused):
        persistence.replace_baseline(
            GAME_ID,
            PERSPECTIVE,
            replace(state, baseline_degraded=True),
            replace(floor, origin_distance_evidence_through_turn=1),
            expected_generation=generation,
        )

    assert persistence.get_evidence_aggregate(GAME_ID, PERSPECTIVE, 2) is None
    assert persistence.get_game_state(GAME_ID) == state
    assert _stored(persistence, 1) == floor


def test_a_layout_prior_write_back_does_not_restore_a_deleted_aggregate(monkeypatch):
    turns = _turn_ladder()
    persistence, _, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 3)
    real_annotate = baseline_ensure.apply_layout_prior_most_probable

    def annotate_during_turn_write(*args, **kwargs):
        assert persistence.invalidate_evidence_from_turn(GAME_ID, PERSPECTIVE, 3) == [3]
        return real_annotate(*args, **kwargs)

    monkeypatch.setattr(
        baseline_ensure, "apply_layout_prior_most_probable", annotate_during_turn_write
    )

    view = read_homeworld_candidate_view(
        _export_ctx(export_services, turns, 3), shell_turn=turns[3]
    )

    assert view.available
    assert persistence.get_evidence_aggregate(GAME_ID, PERSPECTIVE, 3) is None
