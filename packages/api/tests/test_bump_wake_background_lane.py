"""A fleet evidence bump re-admits its rows on the process orchestrator's background lane.

The bump settles, publishes the bumped mark and epoch, and scans its rows on
its own thread: a scores persist drain, or a hull-mask request thread. Its
wake, each row's cancel and re-admit, runs on the lane, so a submit whose
chain fill fetches a missing turn from Planets.nu fetches there. The service
resolves the orchestrator as production does (``peek_compute_orchestrator``).

The shell's streams are stand-ins whose reschedule re-admits the row by
submitting its scope, as a stream controller's reschedule does; the context's
``ensure_turn`` stands in for the Planets.nu client and records the thread of
each fetch. With Backfill earlier turns off, a never-walked player's rows
plan no chain below the shell turn, so there the wake fetches nothing and the
test pins the re-admit thread alone.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import partial

import pytest
from api.analytics.export_context import AnalyticQueryContext, TurnFetchOutcome
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeOrchestrator, ComputeRequest
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import (
    get_compute_orchestrator,
    peek_compute_orchestrator,
    reset_orchestrators_for_tests,
)
from api.compute.scope import ComputeScope
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSuperseded
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import (
    SettingsOnlyTurnFacts,
    enable_backfill_earlier_turns,
    export_chain_query_context,
    fixed_turn_settings,
)

from tests.compute_orchestrator_fixtures import BACKGROUND_LANE_WAIT_SECONDS
from tests.fleet_exports_helpers import host_turn_at
from tests.fleet_fixtures import final_fleet_ledger
from tests.on_walk_helpers import fleet_persistence, shell_scope
from tests.on_walk_live_helpers import LiveStream
from tests.scores_exports_helpers import inference_target_player_id
from tests.walk_band_helpers import SHELL_TURN, Shell, end_shell, open_shell

pytestmark = pytest.mark.usefixtures("no_live_streams", "no_scores_row_runs")

LANE = BACKGROUND_LANE_THREAD_NAME
BUMP_TURN = SHELL_TURN - 1
MISSING_TURN = BUMP_TURN
_INVALIDATION_MODULE = "api.services.inference_invalidation_service"


@pytest.fixture
def orchestrator() -> Iterator[ComputeOrchestrator]:
    """A real orchestrator installed as the process orchestrator; its pool runs no step."""
    reset_orchestrators_for_tests()
    yield get_compute_orchestrator(worker_pool=reset_compute_worker_pool_for_tests(worker_count=0))
    reset_orchestrators_for_tests()


@dataclass
class _Fetches:
    """A Planets.nu stand-in: serves a turn missing from storage and records the fetching thread."""

    stored: dict[int, object]
    missing: dict[int, object]
    threads: list[str] = field(default_factory=list)

    def ensure_turn(self, turn_number: int) -> TurnFetchOutcome:
        self.threads.append(threading.current_thread().name)
        turn = self.missing.pop(turn_number, None)
        if turn is not None:
            self.stored[turn_number] = turn
        if turn_number in self.stored:
            return TurnFetchOutcome.STORED
        return TurnFetchOutcome.FAILED


@dataclass(frozen=True)
class _BumpedShell:
    """One player's live fleet and scoreboard rows at the shell turn, on a context that fetches."""

    ctx: AnalyticQueryContext
    player_id: int
    shell: Shell
    fetches: _Fetches
    rows: InferenceRowPersistenceService
    invalidation: InferenceInvalidationService
    readmits: list[tuple[str, int, int]]
    """Each re-admit's thread, with the epoch and the evidence mark it saw."""

    def rescheduled(self) -> tuple[list[int], list[int]]:
        return (
            self.shell.fleet_stream.rescheduled_player_ids,
            self.shell.scores_stream.rescheduled_player_ids,
        )

    def bump_on_hull_mask_change(self) -> None:
        deleted = self.rows.delete_player_rows(self.ctx.game_id, self.player_id)
        self.invalidation.on_hull_mask_changed(
            self.ctx.game_id, self.ctx.perspective, BUMP_TURN, self.player_id, deleted=deleted
        )

    def bump_in_a_scores_persist_drain(self, orchestrator: ComputeOrchestrator) -> None:
        """Bump from a scores persist callback, run by an orchestrator post-lock drain."""
        persist = partial(
            self.invalidation.on_scores_row_persisted,
            self.ctx.game_id,
            self.ctx.perspective,
            BUMP_TURN,
            self.player_id,
            on_walk=False,
            superseded=RowsSuperseded.empty(self.ctx.game_id),
            rerun=None,
        )
        with orchestrator.observers.condition:
            orchestrator.observers.schedule_post_lock(persist)
        orchestrator.observers.drain_post_lock_callbacks()

    def epoch_and_mark(self) -> tuple[int, int]:
        persistence = fleet_persistence(self.ctx)
        keys = (self.ctx.game_id, self.ctx.perspective, self.player_id)
        return (
            persistence.player_invalidation_generation(*keys),
            persistence.evidence_mark(*keys).evidence_generation,
        )

    def readmit_threads(self) -> set[str]:
        return {thread for thread, _epoch, _mark in self.readmits}


def _readmit_by_submit(
    stream: LiveStream,
    scope_of: Callable[[int], ComputeScope],
    ctx: AnalyticQueryContext,
    on_readmit: Callable[[], None],
) -> None:
    """Make ``stream``'s reschedule submit the row's scope, as a controller's re-admit does."""
    record = stream.reschedule_player

    def reschedule_player(player_id: int) -> bool:
        on_readmit()
        peek_compute_orchestrator().submit(
            ComputeRequest(scope=scope_of(player_id), force_fresh=True, ctx=ctx)
        )
        return record(player_id)

    stream.reschedule_player = reschedule_player


def _bumped_shell(sample_turn, *, backfill_enabled: bool) -> _BumpedShell:
    host, stored = host_turn_at(sample_turn, SHELL_TURN)
    fetches = _Fetches(stored=stored, missing={MISSING_TURN: stored.pop(MISSING_TURN)})
    ctx = export_chain_query_context(host, stored_turns=stored)
    ctx.ensure_turn = fetches.ensure_turn
    if backfill_enabled:
        enable_backfill_earlier_turns(ctx)
    player_id = inference_target_player_id(host)
    shell = open_shell(ctx, player_id, perspective=ctx.perspective, turn=SHELL_TURN)
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    invalidation = InferenceInvalidationService(
        rows,
        fleet_persistence=fleet_persistence(ctx),
        orchestrator=peek_compute_orchestrator,
        stored_turn_facts=SettingsOnlyTurnFacts(fixed_turn_settings(sample_turn.settings)),
    )
    bumped = _BumpedShell(ctx, player_id, shell, fetches, rows, invalidation, readmits=[])

    def record_readmit() -> None:
        bumped.readmits.append((threading.current_thread().name, *bumped.epoch_and_mark()))

    for stream, analytic_id in (
        (shell.fleet_stream, FLEET_ANALYTIC_ID),
        (shell.scores_stream, SCORES_ANALYTIC_ID),
    ):
        _readmit_by_submit(
            stream,
            partial(shell_scope, ctx, analytic_id, SHELL_TURN),
            ctx,
            record_readmit,
        )
    return bumped


def _drain_lane(orchestrator: ComputeOrchestrator) -> None:
    assert orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)


# --- T1: every fetch a wake makes runs on the lane ---


@pytest.mark.parametrize("backfill_enabled", [True, False], ids=["backfill on", "backfill off"])
@pytest.mark.parametrize("trigger", ["scores persist drain", "hull mask change"])
def test_a_bump_wake_fetches_only_on_the_lane(
    sample_turn, orchestrator, hold_background_lane, backfill_enabled, trigger
):
    bumped = _bumped_shell(sample_turn, backfill_enabled=backfill_enabled)
    release = hold_background_lane(orchestrator)

    if trigger == "hull mask change":
        bumped.bump_on_hull_mask_change()
    else:
        bumped.bump_in_a_scores_persist_drain(orchestrator)

    assert bumped.rescheduled() == ([], [])
    assert bumped.fetches.threads == []
    release.set()
    _drain_lane(orchestrator)
    assert bumped.rescheduled() == ([bumped.player_id], [bumped.player_id])
    assert bumped.readmit_threads() == {LANE}
    assert set(bumped.fetches.threads) == ({LANE} if backfill_enabled else set())
    end_shell(bumped.shell)


# --- T2: a woken row plans against the bumped epoch ---


@pytest.mark.parametrize("lane_held", [False, True], ids=["lane idle", "lane held"])
def test_a_woken_row_re_admits_against_the_bumped_epoch_and_mark(
    sample_turn, orchestrator, hold_background_lane, lane_held
):
    bumped = _bumped_shell(sample_turn, backfill_enabled=True)
    epoch_before, mark_before = bumped.epoch_and_mark()
    release = hold_background_lane(orchestrator) if lane_held else threading.Event()

    bumped.bump_on_hull_mask_change()

    bumped_keys = (epoch_before + 1, mark_before + 1)
    assert bumped.epoch_and_mark() == bumped_keys
    release.set()
    _drain_lane(orchestrator)
    assert bumped.readmits == [(LANE, *bumped_keys), (LANE, *bumped_keys)]
    committed = [
        node.generation_at_submit
        for scope, node in orchestrator.nodes.items()
        if scope.player_id == bumped.player_id and node.generation_at_submit is not None
    ]
    assert committed
    assert set(committed) == {epoch_before + 1}
    end_shell(bumped.shell)


# --- T4: a wake that reaches the lane after its stream ended ---


def test_a_live_row_whose_stream_ended_before_the_lane_ran_its_wake_submits_nothing(
    sample_turn, orchestrator, hold_background_lane
):
    bumped = _bumped_shell(sample_turn, backfill_enabled=True)
    release = hold_background_lane(orchestrator)

    bumped.bump_on_hull_mask_change()
    end_shell(bumped.shell)
    release.set()
    _drain_lane(orchestrator)

    assert bumped.rescheduled() == ([], [])
    assert bumped.fetches.threads == []
    assert not any(scope.player_id == bumped.player_id for scope in orchestrator.nodes)


def test_a_held_admission_wake_whose_stream_ended_submits_the_fleet_scope_on_the_lane(
    sample_turn, orchestrator, hold_background_lane, monkeypatch
):
    bumped = _bumped_shell(sample_turn, backfill_enabled=True)
    known_turn = SHELL_TURN
    persistence = fleet_persistence(bumped.ctx)
    monkeypatch.setattr(
        persistence,
        "invalidate_player_ledgers_from_turn",
        lambda *_args, **_kwargs: {known_turn},
    )
    fleet_scope_wakes: list[tuple[ComputeScope, str]] = []
    monkeypatch.setattr(
        f"{_INVALIDATION_MODULE}.wake_fleet_scope",
        lambda scope: fleet_scope_wakes.append((scope, threading.current_thread().name)) or True,
    )
    release = hold_background_lane(orchestrator)

    bumped.invalidation.on_inference_evidence_updated(
        bumped.ctx.game_id, bumped.ctx.perspective, SHELL_TURN, bumped.player_id
    )
    end_shell(bumped.shell)
    release.set()
    _drain_lane(orchestrator)

    assert bumped.rescheduled() == ([], [])
    assert fleet_scope_wakes == [
        (shell_scope(bumped.ctx, FLEET_ANALYTIC_ID, known_turn, bumped.player_id), LANE)
    ]


# --- T5: a fleet ledger save deletes the scores row on its thread and re-admits on the lane ---


def test_a_fleet_ledger_save_on_a_worker_deletes_the_row_in_it_and_re_admits_on_the_lane(
    sample_turn, orchestrator, monkeypatch
):
    bumped = _bumped_shell(sample_turn, backfill_enabled=True)
    rows = bumped.rows
    host_turn = SHELL_TURN
    keys = (bumped.ctx.game_id, bumped.ctx.perspective, host_turn, bumped.player_id)
    rows.put_row_without_notify(
        *keys,
        PersistedInferenceRow(
            status=STATUS_EXACT, summary="stored", solution_count=0, is_complete=True, solutions=[]
        ),
    )
    calls: list[tuple[str, str]] = []
    delete_row = rows.delete_row

    def record_delete(*args) -> RowsSuperseded:
        calls.append(("delete", threading.current_thread().name))
        return delete_row(*args)

    monkeypatch.setattr(rows, "delete_row", record_delete)
    monkeypatch.setattr(
        f"{_INVALIDATION_MODULE}.reschedule_inference_row",
        lambda _scope, _player_id: (
            calls.append(("re-admit", threading.current_thread().name)) or True
        ),
    )
    bumped.invalidation.wire_scores_invalidation_to_fleet_persistence()

    def save_then_drain() -> None:
        saved = fleet_persistence(bumped.ctx).put_ledger(
            bumped.ctx.game_id,
            bumped.ctx.perspective,
            host_turn - 1,
            bumped.player_id,
            final_fleet_ledger(bumped.player_id),
            defer_ledger_persisted_notification=True,
        )
        calls.append(("saved", threading.current_thread().name))
        with orchestrator.observers.condition:
            orchestrator.observers.schedule_post_lock(saved.deferred_notification)
        orchestrator.observers.drain_post_lock_callbacks()

    worker = threading.Thread(target=save_then_drain, name="compute-worker-test")
    worker.start()
    worker.join(timeout=BACKGROUND_LANE_WAIT_SECONDS)
    _drain_lane(orchestrator)

    assert calls == [
        ("delete", "compute-worker-test"),
        ("saved", "compute-worker-test"),
        ("re-admit", LANE),
    ]
    assert rows.get_row(*keys) is None
    end_shell(bumped.shell)
