"""A run that improves a stored scores row solves past it and keeps it until it saves its own.

The ladder runs the real scores ``tier_solve`` wire builder and step on a pool
that never runs work (``ShellLadder``). Its session is marked
``improves_stored_row`` directly, above a cut-off row stored for its scope.
"""

from __future__ import annotations

import queue
from collections.abc import Callable
from dataclasses import replace

import pytest
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.inference_row_runner import TierJobContinue
from api.analytics.military_score_inference.inference_stream_domain_events import (
    HeldSolutionsUpdated,
)
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.scores.tier_row_run_registry import get_row_run
from api.compute.errors import ComputeScopeAbortedError
from api.models.search_effort_level import SearchEffortLevel
from api.services.inference_invalidation_service import InferenceInvalidationService
from api_test_support.export_chain_test_fixtures import SettingsOnlyTurnFacts, fixed_turn_settings

from tests.on_walk_helpers import fleet_persistence
from tests.scores_exports_helpers import (
    GAME_ID,
    cached_inference_row,
    inference_solution,
    put_persisted_row,
)
from tests.scores_ladder_helpers import ShellLadder, durable_row_complete

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

FAST, BALANCED, THOROUGH = SearchEffortLevel
CONTINUE = TierJobContinue()


def _store_row(ladder: ShellLadder, summary: str, effort: RowSearchEffort | None) -> None:
    put_persisted_row(
        ladder.persistence,
        ladder.sample_turn,
        ladder.player_id,
        replace(cached_inference_row(summary), persistence_version=3, search_effort=effort),
    )


def _delete_row(ladder: ShellLadder) -> None:
    ladder.persistence.delete_row(
        GAME_ID, ladder.scope.perspective, ladder.scope.turn, ladder.player_id
    )


def _start_rerun(ladder: ShellLadder) -> None:
    """Submit the ladder's row to improve, at Thorough, a row Balanced cut off."""
    _store_row(ladder, "cut off", RowSearchEffort(BALANCED, is_cut_off=True))
    ladder.session.persistence = ladder.persistence
    ladder.session.search_effort_level = THOROUGH
    ladder.session.improves_stored_row = True
    ladder.submit(runs_when_satisfied=True)


def _start_first_solve(ladder: ShellLadder) -> None:
    """Submit the ladder's row at Thorough with no row stored."""
    ladder.session.search_effort_level = THOROUGH
    ladder.submit(runs_when_satisfied=True)


def test_a_rerun_solves_every_tier_and_replaces_the_stored_row(ladder) -> None:
    _start_rerun(ladder)

    ladder.run_tier(CONTINUE)
    assert ladder.persisted_summary() == "cut off"
    ladder.run_tier(durable_row_complete("searched further"))

    assert len(ladder.tier_steps) == 2
    assert ladder.orchestrator.nodes[ladder.scope].state == "complete"
    assert ladder.persisted_summary() == "searched further"


@pytest.mark.parametrize("start", [_start_rerun, _start_first_solve], ids=["re-run", "first-solve"])
@pytest.mark.parametrize(
    "saved_effort",
    [
        RowSearchEffort(THOROUGH, is_cut_off=True),
        RowSearchEffort(FAST, is_cut_off=False),
        None,
    ],
    ids=["solved-at-the-runs-level", "not-cut-off", "no-search-ran"],
)
def test_a_run_does_not_solve_over_a_row_its_level_cannot_improve(
    ladder, start, saved_effort
) -> None:
    start(ladder)
    _store_row(ladder, "saved meanwhile", saved_effort)

    ladder.run_tier(AssertionError("the run solved"))

    assert ladder.tier_steps == []
    assert ladder.orchestrator.nodes[ladder.scope].state == "complete"
    assert ladder.persisted_summary() == "saved meanwhile"


@pytest.mark.parametrize("start", [_start_rerun, _start_first_solve], ids=["re-run", "first-solve"])
def test_a_run_whose_answer_to_show_the_stored_row_was_discarded_is_asked_again(
    ladder, start
) -> None:
    start(ladder)
    _store_row(ladder, "saved meanwhile", RowSearchEffort(THOROUGH, is_cut_off=False))
    # The wire is built at the moved epoch, so the orchestrator discards the step's answer.
    ladder.bump_prior_fleet_turn()

    ladder.run_tier(durable_row_complete("solved over it"))
    assert ladder.orchestrator.nodes[ladder.scope].state == "running"
    assert len(ladder.submitted_work) == 2
    ladder.run_tier(durable_row_complete("solved over it"))

    assert ladder.tier_steps == []
    assert ladder.orchestrator.nodes[ladder.scope].state == "complete"
    assert ladder.persisted_summary() == "saved meanwhile"


def test_a_rerun_whose_stored_row_was_deleted_solves_as_a_first_solve_does(ladder) -> None:
    _start_rerun(ladder)
    _delete_row(ladder)

    ladder.run_tier(durable_row_complete("solved afresh"))

    assert ladder.persisted_summary() == "solved afresh"


@pytest.mark.parametrize("start", [_start_rerun, _start_first_solve], ids=["re-run", "first-solve"])
@pytest.mark.parametrize(
    ("is_handed_over", "summary"),
    [(False, "solved"), (True, "saved meanwhile")],
    ids=["continued", "handed-over"],
)
def test_a_later_step_asks_about_the_stored_row_only_after_a_hand_over(
    ladder, start, is_handed_over, summary
) -> None:
    start(ladder)
    ladder.run_tier(CONTINUE)
    if is_handed_over:
        ladder.close_stream()
        ladder.open_stream()
    _store_row(ladder, "saved meanwhile", RowSearchEffort(THOROUGH, is_cut_off=False))

    ladder.run_tier(durable_row_complete("solved"))

    assert len(ladder.tier_steps) == (1 if is_handed_over else 2)
    assert ladder.orchestrator.nodes[ladder.scope].state == "complete"
    assert ladder.persisted_summary() == summary


def test_a_runs_level_is_its_ladders_until_a_rebuild_takes_the_sessions(ladder) -> None:
    ladder.session.search_effort_level = FAST
    ladder.submit()
    run = get_row_run(ladder.session.run_id)
    work = ladder.submitted_work[-1]
    work.job_wire_for(ladder.scope)
    assert run.pending_rebuild is not None
    assert run.search_effort_level is FAST

    ladder.run_tier(CONTINUE)
    ladder.session.search_effort_level = THOROUGH
    assert run.search_effort_level is FAST

    ladder.change_mask()
    ladder.submitted_work[-1].job_wire_for(ladder.scope)
    assert run.search_effort_level is THOROUGH


# --- Held solutions ---


def _held_updates(ladder: ShellLadder) -> list[HeldSolutionsUpdated]:
    updates: list[HeldSolutionsUpdated] = []
    while True:
        try:
            event = ladder.session.event_queue.get_nowait()
        except queue.Empty:
            return updates
        if isinstance(event, HeldSolutionsUpdated):
            updates.append(event)


def _ordinary_solve(ladder: ShellLadder) -> None:
    ladder.submit()


def _rerun_with_its_stored_row_deleted(ladder: ShellLadder) -> None:
    _start_rerun(ladder)
    _delete_row(ladder)


@pytest.mark.parametrize(
    ("start", "is_announced"),
    [(_start_rerun, False), (_rerun_with_its_stored_row_deleted, True), (_ordinary_solve, True)],
    ids=["rerun", "rerun-row-deleted", "ordinary"],
)
def test_held_solutions_reach_the_stream_and_move_the_fleet_epoch_only_with_no_stored_row(
    sample_turn,
    persistence,
    make_inference_scheduler,
    start: Callable[[ShellLadder], None],
    is_announced: bool,
) -> None:
    invalidations: list[InferenceInvalidationService] = []
    ladder = ShellLadder(
        sample_turn,
        persistence,
        make_inference_scheduler,
        on_held_solutions_updated=lambda session: invalidations[0].on_inference_evidence_updated(
            session.game_id,
            session.perspective,
            session.turn_number,
            session.player_id,
            durable=False,
        ),
    )
    fleet = fleet_persistence(ladder.ctx)
    invalidations.append(
        InferenceInvalidationService(
            persistence,
            fleet_persistence=fleet,
            stored_turn_facts=SettingsOnlyTurnFacts(fixed_turn_settings(sample_turn.settings)),
        )
    )

    def fleet_epoch() -> int:
        return fleet.player_invalidation_generation(
            GAME_ID, ladder.scope.perspective, ladder.player_id
        )

    start(ladder)
    ladder.run_tier(CONTINUE)
    ladder_state = get_row_run(ladder.session.run_id).ladder.ladder_state
    ladder_state.catalog = ActionCatalog((), (), {})
    ladder_state.merged_solutions = [inference_solution(objective_value=20)]
    before = fleet_epoch()

    ladder.scheduler._emit_held_solutions(ladder.session)

    assert len(_held_updates(ladder)) == 1
    assert (fleet_epoch() != before) is is_announced


# --- A cancelled re-run ---


def test_a_rerun_cancelled_mid_solve_keeps_the_stored_row(ladder) -> None:
    ladder.orchestrator.observers.register_scope_outcome_listener(
        ladder.scheduler._on_orchestrator_scope_outcome
    )
    _start_rerun(ladder)
    result_wire = ladder.execute_tier(durable_row_complete("finished too late"))
    node = ladder.orchestrator.nodes[ladder.scope]

    assert ladder.orchestrator.abort_scope(
        ladder.scope,
        ComputeScopeAbortedError("cancelled"),
        expected_execution_generation=node.execution_generation,
    )
    ladder.complete_tier(result_wire)

    assert ladder.persisted_summary() == "cut off"
