"""A scores row persist is refused when its claim, or its claim's epoch, is no longer current.

The orchestrator checks the epoch before it calls ``persist``, under its own
lock, then releases that lock. The guard repeats the check under the
player's hull mask key lock and fleet's generation lock for fleet@(N-1), and
holds both across the write, so neither a mask change nor a fleet@(N-1) bump
can land between the check and the write. A tier step's persist also asks, in
the same hold of the key lock, whether its ladder claim is still the scope's.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.scores.compute_orchestration import (
    LADDER_STAMP_WIRE_FIELD,
    SCORES_PERSISTENCE_POLICY,
)
from api.analytics.scores.epoch import ScoresEpochPersistGuard, player_row_saves_held
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.hull_mask_overrides import HullMaskOverrides
from api.analytics.scores.persist_guard import RowRunPersistRefused, TierRowPersistGuard
from api.exceptions import DiscardedWorkRefused, ValidationError
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import SettingsOnlyTurnFacts, fixed_turn_settings

from tests.compute_orchestrator_fixtures import BACKGROUND_LANE_WAIT_SECONDS
from tests.on_walk_helpers import fleet_persistence
from tests.scores_exports_helpers import FINISHED_SEARCH_EFFORT, GAME_ID, NO_FLEET_QUERY_CONTEXT
from tests.scores_ladder_helpers import ShellLadder, claim_ladder, durable_row_complete

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

PERSPECTIVE = 1
HOST_TURN = 111
PLAYER_ID = 3


class _RecordingGuard:
    """A guard that admits or refuses, and records when its hold is entered and left."""

    def __init__(self, *, admits: bool) -> None:
        self.admits = admits
        self.events: list[str] = []

    @contextmanager
    def admitted(self) -> Iterator[None]:
        self.events.append("enter")
        try:
            if not self.admits:
                raise DiscardedWorkRefused("stale claim epoch")
            yield
        finally:
            self.events.append("exit")


def _row_complete():
    return durable_row_complete("guarded").row_complete


def _persist(persistence: InferenceRowPersistenceService, guard) -> None:
    persistence.persist_row_complete_guarded(
        _row_complete(),
        guard=guard,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        host_turn=HOST_TURN,
        player_id=PLAYER_ID,
        query_context=NO_FLEET_QUERY_CONTEXT,
        on_walk=True,
        search_effort=FINISHED_SEARCH_EFFORT,
    )


def test_a_refusing_guard_writes_nothing_and_notifies_nothing():
    persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    notified: list[int] = []
    persistence.on_row_persisted = lambda *args, **_kwargs: notified.append(args[3])
    guard = _RecordingGuard(admits=False)

    with pytest.raises(DiscardedWorkRefused):
        _persist(persistence, guard)

    assert persistence.get_row(GAME_ID, PERSPECTIVE, HOST_TURN, PLAYER_ID) is None
    assert notified == []


def test_an_admitted_write_lands_inside_the_hold_and_notifies_after_it():
    persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    guard = _RecordingGuard(admits=True)
    notified: list[tuple[int, int, int, int, bool]] = []

    def on_row_persisted(game_id, perspective, host_turn, player_id, *, on_walk, superseded, rerun):
        guard.events.append("notify")
        notified.append((game_id, perspective, host_turn, player_id, on_walk))

    persistence.on_row_persisted = on_row_persisted

    _persist(persistence, guard)

    stored = persistence.get_row(GAME_ID, PERSPECTIVE, HOST_TURN, PLAYER_ID)
    assert stored is not None and stored.status == STATUS_EXACT
    assert guard.events == ["enter", "exit", "notify"]
    assert notified == [(GAME_ID, PERSPECTIVE, HOST_TURN, PLAYER_ID, True)]


def _claim_epoch_guard(ladder, claim_epoch: int) -> ScoresEpochPersistGuard:
    return ScoresEpochPersistGuard(
        ctx=ladder.ctx,
        scope=ladder.scope,
        epoch=claim_epoch,
    )


def test_the_claim_epoch_guard_refuses_after_a_mask_change(ladder):
    epoch = SCORES_PERSISTENCE_POLICY.invalidation_generation(ladder.ctx, ladder.scope)
    guard = _claim_epoch_guard(ladder, epoch)
    with guard.admitted():
        pass

    ladder.change_mask()

    with pytest.raises(DiscardedWorkRefused), guard.admitted():
        pass


def test_a_mask_change_waits_for_an_admitted_write(ladder):
    epoch = SCORES_PERSISTENCE_POLICY.invalidation_generation(ladder.ctx, ladder.scope)
    overrides: HullMaskOverrides = resolve_scores_services(ladder.ctx).mask_overrides
    changed = threading.Event()

    def change() -> None:
        ladder.change_mask()
        changed.set()

    with _claim_epoch_guard(ladder, epoch).admitted():
        worker = threading.Thread(target=change)
        worker.start()
        assert not changed.wait(timeout=0.2)
        assert overrides.revision(GAME_ID, ladder.player_id) == 0
    worker.join(timeout=5)
    assert changed.is_set()


def test_a_persist_blocked_by_a_mask_change_sweep_is_refused(ladder):
    epoch = SCORES_PERSISTENCE_POLICY.invalidation_generation(ladder.ctx, ladder.scope)
    rows = resolve_scores_services(ladder.ctx).persistence
    sweep = rows.delete_player_rows
    persist_outcomes: list[str] = []
    # Whether the persist had finished when the sweep let go of it.
    finished_inside_sweep: list[bool] = []

    def persist() -> None:
        try:
            with _claim_epoch_guard(ladder, epoch).admitted():
                persist_outcomes.append("admitted")
        except DiscardedWorkRefused:
            persist_outcomes.append("refused")

    persister = threading.Thread(target=persist)

    def sweep_while_a_persist_waits(game_id: int, player_id: int):
        persister.start()
        persister.join(timeout=0.2)
        finished_inside_sweep.append(not persister.is_alive())
        return sweep(game_id, player_id)

    with patch.object(rows, "delete_player_rows", side_effect=sweep_while_a_persist_waits):
        ladder.change_mask()
    persister.join(timeout=5)

    assert finished_inside_sweep == [False]
    assert persist_outcomes == ["refused"]


def _complete_tier_after(
    ladder: ShellLadder, result_wire: object, change: Callable[[], None]
) -> None:
    """Complete the tier step; ``change`` runs just before its save enters the guard."""
    save = ladder.persistence.persist_row_complete_guarded

    def change_then_save(*args, **kwargs) -> None:
        change()
        save(*args, **kwargs)

    with patch.object(ladder.persistence, "persist_row_complete_guarded", change_then_save):
        ladder.complete_tier(result_wire)


def test_a_mask_change_after_the_orchestrators_check_refuses_the_write(ladder):
    ladder.submit()
    result_wire = ladder.execute_tier(durable_row_complete("built from the old mask"))

    _complete_tier_after(ladder, result_wire, ladder.change_mask)

    node = ladder.orchestrator.nodes[ladder.scope]
    assert ladder.persisted_summary() is None
    assert node.state != "failed", node.error
    assert node.state != "complete"


# Each prepares a move of the ladder's fleet term: a direct turn-generation
# bump, and the final fleet@(N-1) ledger write that supersedes the stored one.
MOVE_FLEET_TERM = pytest.mark.parametrize(
    "prepare_fleet_term_move",
    [
        lambda ladder: ladder.bump_prior_fleet_turn,
        lambda ladder: ladder.superseding_prior_fleet_ledger_write(),
    ],
    ids=["turn_generation_bump", "superseding_final_ledger_write"],
)


@MOVE_FLEET_TERM
def test_a_fleet_term_move_after_the_orchestrators_check_refuses_the_write(
    ladder, prepare_fleet_term_move
):
    ladder.submit()
    result_wire = ladder.execute_tier(durable_row_complete("built from the old fleet term"))
    term_before = ladder.fleet_term()
    move_fleet_term = prepare_fleet_term_move(ladder)

    _complete_tier_after(ladder, result_wire, move_fleet_term)

    node = ladder.orchestrator.nodes[ladder.scope]
    assert ladder.fleet_term() != term_before
    assert ladder.persisted_summary() is None
    assert node.state != "failed", node.error
    assert node.state != "complete"


@MOVE_FLEET_TERM
def test_a_fleet_term_move_waits_for_an_admitted_write(ladder, prepare_fleet_term_move):
    epoch = SCORES_PERSISTENCE_POLICY.invalidation_generation(ladder.ctx, ladder.scope)
    term_before = ladder.fleet_term()
    move_fleet_term = prepare_fleet_term_move(ladder)

    with _claim_epoch_guard(ladder, epoch).admitted():
        worker, moved = ladder.start_on_worker(move_fleet_term)
        moved_inside = moved.wait(timeout=0.2)
        term_inside = ladder.fleet_term()
    worker.join(timeout=5)

    assert not moved_inside
    assert term_inside == term_before
    assert moved.is_set()
    assert ladder.fleet_term() != term_before


def _complete_while_a_worker_runs_during_the_write(
    ladder: ShellLadder, summary: str, action: Callable[[], None]
) -> list[tuple[bool, int]]:
    """Persist a durable row, starting ``action`` on a worker inside the row put.

    The put waits briefly for the worker before it writes, and the persist
    joins the worker before it returns. Returns, per row put, whether the
    worker had finished and the fleet term, as seen inside the write.
    """
    ladder.submit()
    result_wire = ladder.execute_tier(durable_row_complete(summary))
    workers: list[threading.Thread] = []
    seen_inside: list[tuple[bool, int]] = []
    put_row = InferenceRowPersistenceService.put_row_without_notify
    persist = type(SCORES_PERSISTENCE_POLICY).persist

    def run_action_during_put(self, *args, **kwargs) -> None:
        worker, done = ladder.start_on_worker(action)
        workers.append(worker)
        seen_inside.append((done.wait(timeout=0.2), ladder.fleet_term()))
        put_row(self, *args, **kwargs)

    def persist_then_join(self, *args, **kwargs) -> None:
        try:
            persist(self, *args, **kwargs)
        finally:
            for worker in workers:
                worker.join(timeout=5)

    with (
        patch.object(
            InferenceRowPersistenceService, "put_row_without_notify", run_action_during_put
        ),
        patch.object(type(SCORES_PERSISTENCE_POLICY), "persist", persist_then_join),
    ):
        ladder.complete_tier(result_wire)
    assert all(not worker.is_alive() for worker in workers)
    return seen_inside


def test_a_fleet_prior_turn_bump_during_the_scores_write_waits_for_it(ladder):
    term_before = ladder.fleet_term()

    seen_inside = _complete_while_a_worker_runs_during_the_write(
        ladder, "written while fleet bumps", ladder.bump_prior_fleet_turn
    )

    node = ladder.orchestrator.nodes[ladder.scope]
    assert len(seen_inside) == 1, "the scores row put was not reached exactly once"
    assert seen_inside == [(False, term_before)], "the fleet bump was not blocked by the write"
    assert ladder.persisted_summary() == "written while fleet bumps"
    assert ladder.fleet_term() != term_before
    assert node.state != "failed", node.error


def test_a_final_prior_fleet_write_during_the_scores_write_waits_then_drops_the_row(
    ladder, monkeypatch
):
    rescheduled: list[tuple[int, int]] = []
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_inference_row",
        lambda scope, player_id: rescheduled.append((scope.turn_number, player_id)),
    )
    InferenceInvalidationService(
        ladder.persistence,
        scheduler=ladder.scheduler,
        fleet_persistence=fleet_persistence(ladder.ctx),
        orchestrator=lambda: ladder.orchestrator,
        stored_turn_facts=SettingsOnlyTurnFacts(fixed_turn_settings(ladder.sample_turn.settings)),
    ).wire_scores_invalidation_to_fleet_persistence()
    term_before = ladder.fleet_term()

    seen_inside = _complete_while_a_worker_runs_during_the_write(
        ladder, "built from the old fleet ledger", ladder.superseding_prior_fleet_ledger_write()
    )
    assert ladder.orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)

    node = ladder.orchestrator.nodes[ladder.scope]
    assert seen_inside == [(False, term_before)], "the ledger write was not blocked by the write"
    assert ladder.fleet_term() != term_before
    assert ladder.persisted_summary() is None
    assert rescheduled == [(ladder.scope.turn, ladder.player_id)]
    assert node.state != "failed", node.error


@pytest.mark.parametrize("flag", [{}, {"improvesStoredRow": "yes"}], ids=["missing", "not-a-bool"])
def test_a_persist_wire_without_its_rerun_flag_is_rejected(ladder, flag):
    ladder.submit()
    result_wire = ladder.execute_tier(durable_row_complete("no re-run flag"))
    payload = dict(result_wire.payload)
    assert payload.pop("improvesStoredRow") is False

    with pytest.raises(TypeError, match="improvesStoredRow"):
        SCORES_PERSISTENCE_POLICY.persist(ladder.ctx, ladder.scope, {**payload, **flag})
    assert ladder.persisted_summary() is None


@pytest.mark.parametrize("stamp", [{}, {LADDER_STAMP_WIRE_FIELD: 0}], ids=["missing", "an-epoch"])
def test_a_persist_wire_without_a_ladder_stamp_is_rejected(ladder, stamp):
    ladder.submit()
    result_wire = ladder.execute_tier(durable_row_complete("no ladder stamp"))
    payload = dict(result_wire.payload)
    del payload[LADDER_STAMP_WIRE_FIELD]

    with pytest.raises(ValidationError, match=LADDER_STAMP_WIRE_FIELD):
        SCORES_PERSISTENCE_POLICY.persist(ladder.ctx, ladder.scope, {**payload, **stamp})
    assert ladder.persisted_summary() is None


# --- The tier guard: the ladder claim, then the epoch ---


@pytest.fixture
def tier_guard(ladder) -> TierRowPersistGuard:
    """The guard of a save made under the ladder's current claim."""
    ladder.submit()
    stamp = ladder.build_wire()[LADDER_STAMP_WIRE_FIELD]
    return TierRowPersistGuard(ctx=ladder.ctx, scope=ladder.scope, stamp=stamp)


def _claim_for_the_next_execution(guard: TierRowPersistGuard) -> None:
    claim = claim_ladder(guard.scope, execution_generation=guard.stamp.execution_generation + 1)
    assert claim is not None and claim.stamp != guard.stamp


def test_the_tier_guard_refuses_a_current_claim_at_a_stale_epoch_as_discarded_work(
    ladder, tier_guard
):
    with tier_guard.admitted():
        pass

    ladder.change_mask()

    with pytest.raises(DiscardedWorkRefused), tier_guard.admitted():
        pass


def test_the_tier_guard_asks_for_the_claim_before_the_epoch(ladder, tier_guard):
    _claim_for_the_next_execution(tier_guard)
    ladder.change_mask()

    with pytest.raises(RowRunPersistRefused), tier_guard.admitted():
        pass


def test_a_claim_made_while_a_save_waits_for_the_players_lock_refuses_that_save(ladder, tier_guard):
    outcomes: list[str] = []

    def save() -> None:
        try:
            with tier_guard.admitted():
                outcomes.append("admitted")
        except RowRunPersistRefused:
            outcomes.append("refused")

    with player_row_saves_held(resolve_scores_services(ladder.ctx), ladder.scope):
        worker, saved = ladder.start_on_worker(save)
        assert not saved.wait(timeout=0.2)
        _claim_for_the_next_execution(tier_guard)
    worker.join(timeout=5)

    assert outcomes == ["refused"]
