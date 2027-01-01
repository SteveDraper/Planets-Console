"""Turn-stored reschedules on the production fleet and scores DAG.

The harness runs the real service stack (a memory backend, a fake Planets.nu
client, the stack's turn-stored hook) on the process orchestrator, whose pool
has no workers: ``run_recorded`` runs the queued steps on the test thread in
pick order, each completion draining here. Backfill earlier turns is on, so
fleet and scores scopes ensure the prior final fleet, and a shell is an
on-walk that assumes the ensure baseline mark while its root plan is open. A
real scores table stream is open at H for one player.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from api.analytics.export_turn_fill import DependencyChainFillError
from api.analytics.fleet.evidence_mark_store import FleetEvidenceMarkStore
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.scores.tier_row_run_registry import get_row_run
from api.compute import orchestrator_submission
from api.concepts.ship_id_holds import OPENING_TURN
from api.exceptions import DiscardedWorkRefused
from api.services.evidence_bump import WakeTarget
from api.services.inference_invalidation_service import (
    InferenceInvalidationService,
    ScoresTurnWritePlan,
)
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.row_stream_resolution import RowStreamResolutionState
from api.streaming.table_stream.row_stream_resolution_registry import get_stream_resolution

from tests.off_mode_catch_up_helpers import player_ledger
from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
)
from tests.turn_stored_harness_helpers import (
    DEFAULT_RECURSION_LIMIT,
    GAME_ID,
    PERSPECTIVE,
    stack_depth,
)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


@dataclass
class _WakeRecord:
    turn: int
    is_mark_stored: bool
    mark_seen: object
    scores_node_state: str | None


def _record_wakes(dag: ProductionDag, monkeypatch) -> tuple[list[_WakeRecord], threading.Event]:
    """Record what each scores wake sees as it starts; set the event as each one returns."""
    wakes: list[_WakeRecord] = []
    woke = threading.Event()
    real_wake = InferenceInvalidationService.wake_for_turn_write
    stream_scope = dag.scope("scores", STREAM_TURN)

    def wake(self, plan: ScoresTurnWritePlan, ledger_wake: tuple[WakeTarget, ...]) -> None:
        node = dag.orchestrator.nodes.get(stream_scope)
        wakes.append(
            _WakeRecord(
                turn=plan.write.turn_number,
                is_mark_stored=dag.is_mark_stored(),
                mark_seen=dag.fleet.evidence_mark(GAME_ID, PERSPECTIVE, dag.player_id),
                scores_node_state=None if node is None else node.state,
            )
        )
        try:
            real_wake(self, plan, ledger_wake)
        finally:
            woke.set()

    monkeypatch.setattr(InferenceInvalidationService, "wake_for_turn_write", wake)
    return wakes, woke


def _record_stream_run_registrations(monkeypatch, turn: int) -> list[str]:
    """Run ids of every scores row run enqueued at ``turn``, by a connect or an in-step admit."""
    registered: list[str] = []

    def recording(real_enqueue):
        def enqueue(self, session, *args, **kwargs):
            if session.turn_number == turn:
                registered.append(session.run_id)
            return real_enqueue(self, session, *args, **kwargs)

        return enqueue

    for name in ("enqueue_tier_ladder", "enqueue_step_tier_ladder"):
        monkeypatch.setattr(
            InferenceRowScheduler, name, recording(getattr(InferenceRowScheduler, name))
        )
    return registered


# --- Case 7: the stale run during the fill ---


@pytest.mark.parametrize(
    ("order", "expected_registrations"),
    [
        # scores@H is dispatchable at the exit drain: its export admit registers
        # a STREAM run first, and the held re-admit then registers a newer one.
        ("dispatchable", 2),
        # scores@H waits on fleet@H-1: the re-admit registers first, and the
        # later export admit finds its run.
        ("waiting on fleet", 1),
    ],
)
def test_the_stale_run_is_replaced_and_both_orders_converge(
    dag, monkeypatch, order, expected_registrations
):
    dag.open_stream()
    dag.hold_the_stream_row_tier_solve()
    old_run_id = dag.bound_run_id()
    old_node = dag.orchestrator.nodes[dag.scope("scores", STREAM_TURN)]
    if order == "waiting on fleet":
        dag.fleet.unlink_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, (STREAM_TURN - 1,))
    dag.game.store_turns([STREAM_TURN + 2])
    wakes, woke = _record_wakes(dag, monkeypatch)
    registered = _record_stream_run_registrations(monkeypatch, STREAM_TURN)
    events_before = len(dag.stream.events)
    outcome: dict[str, object] = {}

    def ensure() -> None:
        # One batch whose first root fills H+1 and whose second is scores@H.
        outcome["handles"] = dag.orchestrator.ensure_scopes(
            (dag.request("scores", STREAM_TURN + 2), dag.request("scores", STREAM_TURN)),
            timeout=WAIT_SECONDS,
        )

    ensurer = threading.Thread(target=ensure, name="ensure", daemon=True)
    ensurer.start()
    assert woke.wait(WAIT_SECONDS)
    dag.run_until(ensurer)

    assert dag.game.planets.fetched_turns() == [STREAM_TURN + 1]
    assert [handle.state for handle in outcome["handles"]] == ["complete", "complete"]
    # The old node was aborted by the hook and replaced by the outer before the
    # held re-admit ran; its run is gone, so no evidence from it reached the
    # scores row or any fleet ledger finalized on it.
    assert old_node.state == "failed"
    assert dag.orchestrator.nodes[dag.scope("scores", STREAM_TURN)] is not old_node
    assert get_row_run(old_run_id) is None
    expected_state_at_wake = "running" if order == "dispatchable" else "waiting_deps"
    assert [wake.scores_node_state for wake in wakes] == [expected_state_at_wake]
    assert len(registered) == expected_registrations
    # One terminal per player, no hung row, and the re-admit's run is bound.
    bound_run_id = dag.bound_run_id()
    controller_scope = dag.controller.scope
    dag.end_stream_once_its_row_is_read()
    (terminal,) = dag.stream.terminals_after(events_before)
    assert dag.stream.events[-1] == terminal
    assert bound_run_id == registered[-1]
    assert dag.scores_scheduler.row_run_for_player(controller_scope, dag.player_id) is None
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)


@pytest.mark.allows_contained_callback_errors
def test_a_held_readmit_whose_submit_fails_closes_its_row_with_an_error(dag, monkeypatch):
    """The held re-admit runs at the outermost root-plan exit; its chain fill raises."""
    dag.open_stream()
    dag.hold_the_stream_row_tier_solve()
    dag.game.store_turns([STREAM_TURN + 2])
    registered = _record_stream_run_registrations(monkeypatch, STREAM_TURN)
    waking = threading.Event()
    woke = threading.Event()
    at_wake_end: dict[str, object] = {}
    real_wake = InferenceInvalidationService.wake_for_turn_write
    real_prepare = orchestrator_submission.prepare_dependency_chain_turns

    def wake(self, plan: ScoresTurnWritePlan, ledger_wake: tuple[WakeTarget, ...]) -> None:
        waking.set()
        try:
            real_wake(self, plan, ledger_wake)
        finally:
            waking.clear()
            failed_run_id = registered[-1]
            at_wake_end["failed_run_id"] = failed_run_id
            at_wake_end["resolution"] = get_stream_resolution(failed_run_id).state
            at_wake_end["is_closed"] = stream_drain.is_closed(failed_run_id)
            woke.set()

    def prepare(ctx, analytic_id, export_scope, **kwargs):
        if waking.is_set() and analytic_id == "scores":
            raise DependencyChainFillError(
                "turn 5 could not be fetched",
                reason="turn_fetch_failed",
                missing_turn=5,
                client_detail="Turn 5 could not be loaded.",
            )
        return real_prepare(ctx, analytic_id, export_scope, **kwargs)

    monkeypatch.setattr(InferenceInvalidationService, "wake_for_turn_write", wake)
    monkeypatch.setattr(orchestrator_submission, "prepare_dependency_chain_turns", prepare)
    events_before = len(dag.stream.events)

    ensurer = threading.Thread(
        target=lambda: dag.orchestrator.ensure_scopes(
            (dag.request("scores", STREAM_TURN + 2), dag.request("scores", STREAM_TURN)),
            timeout=WAIT_SECONDS,
        ),
        name="ensure",
        daemon=True,
    )
    ensurer.start()
    assert woke.wait(WAIT_SECONDS)
    dag.run_until(ensurer)

    failed_run_id = at_wake_end["failed_run_id"]
    assert at_wake_end["resolution"] is RowStreamResolutionState.SOFT_PROVISIONAL
    assert at_wake_end["is_closed"] is True
    assert dag.bound_run_id() == failed_run_id
    controller_scope = dag.controller.scope
    dag.end_stream_once_its_row_is_read()
    first_terminal = dag.stream.terminals_after(events_before)[0]
    assert first_terminal["type"] == "error"
    assert first_terminal["runId"] == failed_run_id
    assert dag.scores_scheduler.row_run_for_player(controller_scope, dag.player_id) is None
    assert failed_run_id not in dag.scores_scheduler._runs


# --- Cases 1 and 3: the evidence mark the held wake sees ---


def _open_the_stream_off_any_walk(dag: ProductionDag) -> None:
    """Open the stream with Backfill earlier turns off and run nothing, so no mark is stored.

    Then turn the setting on for the outer submit.
    """
    dag.set_backfill_earlier_turns(False)
    dag.open_stream()
    assert not dag.is_mark_stored()
    dag.set_backfill_earlier_turns(True)


def test_the_held_wake_sees_the_mark_the_outer_on_walk_stored(dag, monkeypatch):
    _open_the_stream_off_any_walk(dag)
    dag.game.store_turns([STREAM_TURN + 2])
    wakes, _woke = _record_wakes(dag, monkeypatch)

    with dag.orchestrator.permit_turn_fetch():
        dag.orchestrator.submit(dag.request("fleet", STREAM_TURN + 2))

    assert dag.game.planets.fetched_turns() == [STREAM_TURN + 1]
    stored = dag.fleet.evidence_mark(GAME_ID, PERSPECTIVE, dag.player_id)
    assert dag.is_mark_stored()
    # The wake ran after the outer plan stored its mark and its assumption ended.
    assert [(wake.turn, wake.is_mark_stored, wake.mark_seen) for wake in wakes] == [
        (STREAM_TURN + 1, True, stored)
    ]


class _MarkWriteRefused(RuntimeError):
    pass


def _refuse_the_first_mark_write(monkeypatch) -> None:
    """Refuse the outer on-walk's mark write, which refuses its plan; later writes land."""
    real_replace = FleetEvidenceMarkStore._replace
    refused: list[bool] = []

    def refuse_once(self, *args):
        if not refused:
            refused.append(True)
            raise _MarkWriteRefused("mark write refused")
        real_replace(self, *args)

    monkeypatch.setattr(FleetEvidenceMarkStore, "_replace", refuse_once)


@pytest.mark.parametrize("failure", ["chain fill error", "plan refused"])
def test_held_wakes_do_not_see_the_failed_outer_assumed_mark(dag, monkeypatch, failure):
    _open_the_stream_off_any_walk(dag)
    outer_turn = STREAM_TURN + 3
    dag.game.store_turns([outer_turn])
    if failure == "chain fill error":
        dag.game.planets.failing_turns = {STREAM_TURN + 2}
        expected_error: type[BaseException] = DependencyChainFillError
    else:
        _refuse_the_first_mark_write(monkeypatch)
        expected_error = _MarkWriteRefused
    wakes, _woke = _record_wakes(dag, monkeypatch)

    with pytest.raises(expected_error), dag.orchestrator.permit_turn_fetch():
        dag.orchestrator.submit(dag.request("fleet", outer_turn))

    # Inside the outer plan the absent mark read as the assumed baseline. Each
    # held wake ran after that assumption ended: the first saw nothing stored,
    # and none saw an assumed mark (a later one may see what an earlier
    # re-admit's own plan stored).
    stored_before_failing = (
        [STREAM_TURN + 1] if failure == "chain fill error" else [STREAM_TURN + 1, STREAM_TURN + 2]
    )
    assert [wake.turn for wake in wakes] == stored_before_failing
    assert not wakes[0].is_mark_stored
    assert all(wake.mark_seen.is_absent is not wake.is_mark_stored for wake in wakes)


# --- Case 5: the wake registers work against the bumped epoch ---


def test_fleet_work_the_wake_registers_is_not_refused(dag, monkeypatch):
    dag.open_stream()
    dag.run_recorded()
    prior_turn = STREAM_TURN - 1
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, prior_turn, dag.player_id)
    # The re-admit must rebuild fleet@H-1, and the stored turn's invalidation
    # deletes a ledger of the player above it, which bumps the player's epoch.
    dag.fleet.unlink_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, (prior_turn,))
    dag.fleet.put_ledger(
        GAME_ID,
        PERSPECTIVE,
        STREAM_TURN + 1,
        dag.player_id,
        player_ledger(dag.player_id, ship_id=1),
    )
    epoch_before = dag.fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, dag.player_id)
    prior_fleet_scope = dag.scope("fleet", prior_turn)
    stream_scope = dag.scope("scores", STREAM_TURN)
    epoch_at_re_admit: list[int] = []

    def record_epoch_when_the_re_admit_registers(kind, scope, *_rest) -> None:
        # The re-admit replaces the row's node, and plans fleet@H-1 in the same hold.
        if kind == "force_fresh_replace" and scope == stream_scope:
            epoch_at_re_admit.append(
                dag.fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, dag.player_id)
            )

    dag.orchestrator.observers.register_lifecycle_listener(record_epoch_when_the_re_admit_registers)

    dag.game.store_turn_outside_any_root_plan(STREAM_TURN + 1)
    dag.run_recorded()

    # The wake registered its work after the invalidation bumped the epoch,
    # so the fleet@H-1 it planned lands instead of being refused as stale.
    epoch_after = dag.fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, dag.player_id)
    assert epoch_after > epoch_before
    assert epoch_at_re_admit == [epoch_after]
    assert dag.orchestrator.nodes[prior_fleet_scope].state == "complete"
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, prior_turn, dag.player_id)


# --- Case 6: a turn-1 write during a first-time fleet put ---


def test_a_first_fleet_put_refused_by_the_turn_one_roster_bump_reruns_with_turn_one(
    dag, monkeypatch
):
    first_reliable_turn = dag.game.turns.sample_turn.settings.acceleratedturns
    dag.game.forget_turns([OPENING_TURN])
    # Only the write below stores turn 1: the submit's own opening-turn fetch is off.
    dag.game.stack.turns.opening_turn_attempts.record_opening_turn_failure(GAME_ID, PERSPECTIVE)
    assert dag.fleet.get_ledger(GAME_ID, PERSPECTIVE, first_reliable_turn, dag.player_id) is None
    has_turn_one_at_build: list[bool] = []
    real_build = FleetTurnContext.build.__func__

    def build(cls, turn, turns) -> FleetTurnContext:
        if turn.settings.turn == first_reliable_turn:
            has_turn_one_at_build.append(turns.opening_starter_evidence() is not None)
        return real_build(cls, turn, turns)

    monkeypatch.setattr(FleetTurnContext, "build", classmethod(build))
    put_outcomes: list[str] = []
    real_put = FleetSnapshotPersistenceService.put_ledger

    def put_ledger(self, game_id, perspective, turn_number, player_id, persisted, **kwargs):
        is_first_put = player_id == dag.player_id and not put_outcomes
        if is_first_put:
            dag.game.store_turn_outside_any_root_plan(OPENING_TURN)
        try:
            stored = real_put(
                self, game_id, perspective, turn_number, player_id, persisted, **kwargs
            )
        except DiscardedWorkRefused:
            if player_id == dag.player_id:
                put_outcomes.append("refused")
            raise
        if player_id == dag.player_id:
            put_outcomes.append("stored")
        return stored

    monkeypatch.setattr(FleetSnapshotPersistenceService, "put_ledger", put_ledger)
    fleet_scope = dag.scope("fleet", first_reliable_turn)

    dag.orchestrator.submit(dag.request("fleet", first_reliable_turn))
    dag.run_recorded()

    assert put_outcomes[0] == "refused"
    assert put_outcomes[-1] == "stored"
    assert has_turn_one_at_build[0] is False
    assert has_turn_one_at_build[-1] is True
    assert dag.orchestrator.nodes[fleet_scope].state == "complete"
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, first_reliable_turn, dag.player_id)


# --- Frame depth with the production catalogs ---

SHORT_CHAIN_TURNS = 50
LONG_CHAIN_TURNS = 300


def _deepest_walk_level_while_filling(dag: ProductionDag, monkeypatch, chain_turns: int) -> int:
    """Fill and plan fleet@chain_turns from its floor; return the walk's deepest stack.

    The depth is sampled where the dependency walk reads each scope's turn floor,
    which it does once per dependency edge at every level.
    """
    import api.analytics.export_dependency_walk as dependency_walk

    deepest = [0]
    real_floor = dependency_walk.ensure_dependency_turn_floor

    def ensure_dependency_turn_floor(ctx, scope):
        deepest[0] = max(deepest[0], stack_depth())
        return real_floor(ctx, scope)

    monkeypatch.setattr(
        dependency_walk, "ensure_dependency_turn_floor", ensure_dependency_turn_floor
    )
    dag.game.planets.fetches.clear()
    dag.game.store_turns([chain_turns])
    floor = dag.game.turns.sample_turn.settings.acceleratedturns
    missing = [
        turn
        for turn in range(floor, chain_turns)
        if not dag.game.stack.turns.is_turn_stored(GAME_ID, PERSPECTIVE, turn)
    ]
    base = stack_depth()

    with dag.orchestrator.permit_turn_fetch():
        dag.orchestrator.submit(dag.request("fleet", chain_turns))

    assert dag.game.planets.fetched_turns() == missing
    assert set(dag.game.planets.nesting_by_turn().values()) == {1}
    monkeypatch.setattr(dependency_walk, "ensure_dependency_turn_floor", real_floor)
    return deepest[0] - base


def test_the_production_walk_of_a_long_chain_stays_under_the_default_limit(dag, monkeypatch):
    assert sys.getrecursionlimit() == DEFAULT_RECURSION_LIMIT

    short = _deepest_walk_level_while_filling(dag, monkeypatch, SHORT_CHAIN_TURNS)
    long = _deepest_walk_level_while_filling(dag, monkeypatch, LONG_CHAIN_TURNS)

    frames_per_level = (long - short) / (LONG_CHAIN_TURNS - SHORT_CHAIN_TURNS)
    assert frames_per_level == int(frames_per_level)
    assert long < DEFAULT_RECURSION_LIMIT
