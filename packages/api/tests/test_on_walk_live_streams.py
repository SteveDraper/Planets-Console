"""Live-stream on-walk re-admission: immediate and deferred re-admits per player.

The first tests drive stand-in streams that record each re-admit. The rest
open real fleet and scoreboard controllers and show that a Backfill-on
re-admit gives each row class exactly what a fresh connect would.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace

import pytest
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.fleet_table_stream_connect_policy import FleetTableStreamConnectPolicy
from api.analytics.fleet.fleet_table_stream_controller import FleetTableStreamController
from api.analytics.fleet.fleet_table_stream_registry import (
    detach_fleet_table_stream,
    get_fleet_table_stream_registry,
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.fleet_table_stream_rows import (
    CachedCompletePlayerAdmission,
    PlayerStreamAdmission,
)
from api.analytics.fleet.fleet_table_stream_scheduler import FleetTableStreamScheduler
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.types import FleetMaterializationProvenance
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_rows import (
    ImmediateRowAdmission,
    RowStreamAdmission,
    ScheduleRowAdmission,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_table_stream_connect_policy import (
    InferenceTableStreamConnectPolicy,
)
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    detach_inference_table_stream,
    get_inference_table_stream_registry,
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.analytics.on_walk_live import submit_on_walks_for_live_streams
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeNodeRun
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator, reset_orchestrators_for_tests
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.models.enums import PlayerStatus
from api.serialization.backfill_earlier_turns import (
    backfill_earlier_turns_document,
    backfill_earlier_turns_store_key,
)
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api.streaming.table_stream.connect import AdmissionDispatch
from api_test_support.export_chain_test_fixtures import enable_backfill_earlier_turns

from tests.inference_observation_helpers import reported_row_observation
from tests.off_mode_catch_up_helpers import context_at_turn, player_ledger, write_evidence_mark
from tests.on_walk_helpers import fleet_persistence, shell_scope
from tests.on_walk_live_helpers import (
    attach_stream,
    bare_orchestrator,
    roster_player_ids,
    wait_for_readmits,
    wait_for_unblocked_readmits,
)
from tests.scores_exports_helpers import first_player_id, inference_target_player_id
from tests.scores_row_lifecycle_test_helpers import score_for_player
from tests.table_stream_test_helpers import end_stream_inline
from tests.test_fleet_eliminated_player import _stamp_player
from tests.test_scores_row_awaits_walk import (
    HOST_TURN,
    MARK_GENERATION,
    PRIOR_TURN,
    put_ensure_final_prior,
    stored_complete_row,
)


def test_live_streams_readmit_every_player_on_every_stream(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_ids = roster_player_ids(host)
    fleet_scope = FleetTableStreamScope(ctx.game_id, ctx.perspective, 10)
    scores_scope = InferenceStreamScope(ctx.game_id, ctx.perspective, 10)
    fleet = attach_stream(get_fleet_table_stream_registry(), fleet_scope, host, ctx, player_ids)
    scores = attach_stream(
        get_inference_table_stream_registry(), scores_scope, host, ctx, player_ids
    )
    try:
        wait_for_readmits(
            submit_on_walks_for_live_streams(ctx.game_id, orchestrator=bare_orchestrator())
        )
    finally:
        reset_fleet_table_stream_registry_for_tests()
        reset_inference_table_stream_registry_for_tests()

    assert sorted(fleet.readmitted_player_ids) == sorted(player_ids)
    assert sorted(scores.readmitted_player_ids) == sorted(player_ids)


def test_a_stream_readmits_only_the_players_it_was_opened_for(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    roster = roster_player_ids(host)
    assert len(roster) >= 2
    opened_for = roster[:1]
    fleet_scope = FleetTableStreamScope(ctx.game_id, ctx.perspective, 10)
    fleet = attach_stream(get_fleet_table_stream_registry(), fleet_scope, host, ctx, opened_for)
    try:
        wait_for_readmits(
            submit_on_walks_for_live_streams(ctx.game_id, orchestrator=bare_orchestrator())
        )
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert fleet.readmitted_player_ids == opened_for


def test_an_eliminated_player_is_not_readmitted(sample_turn):
    shell_turn = 10
    eliminated = first_player_id(sample_turn)
    stamped = _stamp_player(
        sample_turn,
        eliminated,
        status=int(PlayerStatus.ELIMINATED),
        statusturn=shell_turn,
        turn_number=shell_turn,
    )
    host, ctx = context_at_turn(stamped, shell_turn)
    enable_backfill_earlier_turns(ctx)
    roster = roster_player_ids(host)
    assert eliminated in roster and len(roster) >= 2
    fleet_scope = FleetTableStreamScope(ctx.game_id, ctx.perspective, shell_turn)
    scores_scope = InferenceStreamScope(ctx.game_id, ctx.perspective, shell_turn)
    fleet = attach_stream(get_fleet_table_stream_registry(), fleet_scope, host, ctx, roster)
    scores = attach_stream(get_inference_table_stream_registry(), scores_scope, host, ctx, roster)
    try:
        wait_for_readmits(
            submit_on_walks_for_live_streams(ctx.game_id, orchestrator=bare_orchestrator())
        )
    finally:
        reset_fleet_table_stream_registry_for_tests()
        reset_inference_table_stream_registry_for_tests()

    assert sorted(fleet.readmitted_player_ids) == sorted(set(roster) - {eliminated})
    assert sorted(scores.readmitted_player_ids) == sorted(set(roster) - {eliminated})


def test_a_stream_without_a_query_context_is_skipped_quietly(sample_turn, caplog):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_ids = roster_player_ids(host)
    fleet_scope = FleetTableStreamScope(ctx.game_id, ctx.perspective, 10)
    scores_scope = InferenceStreamScope(ctx.game_id, ctx.perspective, 10)
    fleet = attach_stream(get_fleet_table_stream_registry(), fleet_scope, host, ctx, player_ids)
    scores = attach_stream(
        get_inference_table_stream_registry(), scores_scope, host, None, player_ids
    )
    try:
        with caplog.at_level(logging.DEBUG, logger="api.analytics.on_walk_live"):
            wait_for_readmits(
                submit_on_walks_for_live_streams(ctx.game_id, orchestrator=bare_orchestrator())
            )
    finally:
        reset_fleet_table_stream_registry_for_tests()
        reset_inference_table_stream_registry_for_tests()

    assert sorted(fleet.readmitted_player_ids) == sorted(player_ids)
    assert scores.readmitted_player_ids == []
    assert not scores.wake_multiplex.is_set()
    assert caplog.records == []


def test_no_live_stream_does_not_create_an_orchestrator(sample_turn, monkeypatch):
    _host, ctx = context_at_turn(sample_turn, 10)

    def refuse():
        raise AssertionError("orchestrator created")

    monkeypatch.setattr("api.analytics.on_walk_live.get_compute_orchestrator", refuse)
    try:
        assert submit_on_walks_for_live_streams(ctx.game_id) == []
        attach_stream(
            get_fleet_table_stream_registry(),
            FleetTableStreamScope(ctx.game_id, ctx.perspective, 10),
            _host,
            None,
            roster_player_ids(_host),
        )
        submit_on_walks_for_live_streams(ctx.game_id)
    finally:
        reset_fleet_table_stream_registry_for_tests()


def _off_setting_node(scope: ComputeScope) -> ComputeNodeRun:
    return ComputeNodeRun(
        scope=scope,
        dependency_scopes=(),
        state="running",
        submission_open=SubmissionOpen(open_turn=10, backfill_earlier_turns=False),
    )


def _notify(orchestrator, node: ComputeNodeRun, state: str) -> None:
    node.state = state
    orchestrator.observers.notify_scope_outcome(node)
    orchestrator.observers.drain_post_lock_callbacks()


def test_off_setting_fleet_defers_one_player_until_the_node_is_terminal(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_ids = roster_player_ids(host)
    assert len(player_ids) >= 2
    blocked = player_ids[0]
    free = player_ids[1]
    fleet = attach_stream(
        get_fleet_table_stream_registry(),
        FleetTableStreamScope(ctx.game_id, ctx.perspective, 10),
        host,
        ctx,
        player_ids,
    )
    orchestrator = bare_orchestrator()
    node = _off_setting_node(shell_scope(ctx, FLEET_ANALYTIC_ID, 9, blocked))
    orchestrator.nodes[node.scope] = node
    try:
        started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        wait_for_unblocked_readmits(orchestrator, started)
        assert free in fleet.readmitted_player_ids
        assert blocked not in fleet.readmitted_player_ids

        _notify(orchestrator, node, "parked")
        assert blocked not in fleet.readmitted_player_ids

        _notify(orchestrator, node, "failed")
        wait_for_readmits(started)
        assert fleet.readmitted_player_ids.count(blocked) == 1
    finally:
        reset_fleet_table_stream_registry_for_tests()


def test_deferred_readmit_skips_a_closed_stream_or_a_setting_that_turned_off(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    scope = FleetTableStreamScope(ctx.game_id, ctx.perspective, 10)
    stream = attach_stream(get_fleet_table_stream_registry(), scope, host, ctx, [player_id])
    orchestrator = bare_orchestrator()
    node = _off_setting_node(shell_scope(ctx, FLEET_ANALYTIC_ID, 9, player_id))
    orchestrator.nodes[node.scope] = node
    try:
        started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        fleet_persistence(ctx)._storage.put(
            backfill_earlier_turns_store_key(ctx.game_id),
            backfill_earlier_turns_document(False),
        )
        _notify(orchestrator, node, "complete")
        wait_for_readmits(started)
        assert stream.readmitted_player_ids == []
    finally:
        reset_fleet_table_stream_registry_for_tests()

    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    stream = attach_stream(get_fleet_table_stream_registry(), scope, host, ctx, [player_id])
    orchestrator = bare_orchestrator()
    node = _off_setting_node(shell_scope(ctx, FLEET_ANALYTIC_ID, 9, player_id))
    orchestrator.nodes[node.scope] = node
    try:
        started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        reset_fleet_table_stream_registry_for_tests()
        _notify(orchestrator, node, "failed")
        wait_for_readmits(started)
        assert stream.readmitted_player_ids == []
    finally:
        reset_fleet_table_stream_registry_for_tests()


@pytest.mark.parametrize(
    ("closed_analytics", "is_reopened", "readmitted_analytics"),
    [
        ({FLEET_ANALYTIC_ID, SCORES_ANALYTIC_ID}, False, set()),
        ({FLEET_ANALYTIC_ID}, False, {SCORES_ANALYTIC_ID}),
        ({FLEET_ANALYTIC_ID, SCORES_ANALYTIC_ID}, True, set()),
        ({FLEET_ANALYTIC_ID}, True, {SCORES_ANALYTIC_ID}),
    ],
)
def test_an_off_setting_waiter_readmits_nothing_on_a_shell_stream_that_closed(
    sample_turn, closed_analytics, is_reopened, readmitted_analytics
):
    """A closed shell stays closed for the waiter even when its scope reopens.

    A stream reopened at the same scope before the blocker completes is a new
    controller: the waiter re-admits neither the closed controller nor the
    reopened one, which admitted its own rows on connect.
    """
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    registries = {
        FLEET_ANALYTIC_ID: (
            get_fleet_table_stream_registry(),
            FleetTableStreamScope(ctx.game_id, ctx.perspective, 10),
            detach_fleet_table_stream,
        ),
        SCORES_ANALYTIC_ID: (
            get_inference_table_stream_registry(),
            InferenceStreamScope(ctx.game_id, ctx.perspective, 10),
            detach_inference_table_stream,
        ),
    }
    streams = {
        analytic_id: attach_stream(registry, scope, host, ctx, [player_id])
        for analytic_id, (registry, scope, _detach) in registries.items()
    }
    reopened = {}
    orchestrator = bare_orchestrator()
    node = _off_setting_node(shell_scope(ctx, FLEET_ANALYTIC_ID, 9, player_id))
    orchestrator.nodes[node.scope] = node

    def readmitted(streams_by_analytic) -> set[str]:
        return {
            analytic_id
            for analytic_id, stream in streams_by_analytic.items()
            if stream.readmitted_player_ids
        }

    try:
        started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        assert readmitted(streams) == set()
        for analytic_id in closed_analytics:
            registry, scope, detach = registries[analytic_id]
            detach(streams[analytic_id].stream_token)
            if is_reopened:
                reopened[analytic_id] = attach_stream(registry, scope, host, ctx, [player_id])

        _notify(orchestrator, node, "complete")
        wait_for_readmits(started)
        assert readmitted(streams) == readmitted_analytics
        assert readmitted(reopened) == set()

        wait_for_readmits(submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator))
        assert readmitted(reopened) == set(reopened)
    finally:
        reset_fleet_table_stream_registry_for_tests()
        reset_inference_table_stream_registry_for_tests()


# --- Real controllers: a Backfill-on re-admit is what a fresh connect would do ---


@dataclass(frozen=True)
class _ScoresRow:
    """One scoreboard row on a real, attached stream at ``HOST_TURN``, with Backfill on."""

    ctx: AnalyticQueryContext
    player_id: int
    rows: InferenceRowPersistenceService
    controller: InferenceTableStreamController

    def store_row(self, *, generation: int) -> None:
        self.rows.put_row_without_notify(
            self.ctx.game_id,
            self.ctx.perspective,
            HOST_TURN,
            self.player_id,
            replace(stored_complete_row(), evidence_generation=generation),
        )

    def put_prior(self, *, generation: int) -> None:
        put_ensure_final_prior(self.ctx, self.player_id, generation=generation)

    def fresh_connect_admission(self) -> RowStreamAdmission:
        """What a connect opened now would admit for the row."""
        controller = self.controller
        return InferenceTableStreamConnectPolicy(
            controller=controller,
            scheduler=controller.scheduler,
            stream_scope=controller.scope,
            stream_token=controller.stream_token,
        ).resolve_admission(self.player_id)

    def readmit(self) -> None:
        _readmit_live_rows(self.ctx.game_id)


def _readmit_live_rows(game_id: int) -> None:
    """Turn Backfill on for the game's live streams and wait for the re-admits.

    The on-walk thread submits nothing itself: every row's work goes through
    its controller's re-admit.
    """
    orchestrator = bare_orchestrator()
    submitted: list[object] = []
    orchestrator.submit = submitted.append
    wait_for_readmits(submit_on_walks_for_live_streams(game_id, orchestrator=orchestrator))
    assert submitted == []


@pytest.fixture
def open_scores_row(sample_turn):
    """Open a real scoreboard stream for one player, under a mark at the prior turn."""
    opened: list[InferenceTableStreamController] = []

    def open_row(*, is_skip: bool = False) -> _ScoresRow:
        host, ctx = context_at_turn(sample_turn, HOST_TURN)
        enable_backfill_earlier_turns(ctx)
        player_id = first_player_id(host) if is_skip else inference_target_player_id(host)
        write_evidence_mark(
            fleet_persistence(ctx),
            ctx.game_id,
            ctx.perspective,
            player_id,
            generation=MARK_GENERATION,
            applies_from=PRIOR_TURN,
        )
        rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
        scheduler = InferenceRowScheduler(defer_orchestrator_submit=True)
        scope = InferenceStreamScope(ctx.game_id, ctx.perspective, HOST_TURN)
        controller = InferenceTableStreamController(
            scope=scope,
            stream_token=scheduler.begin_scope(scope),
            turn=host,
            reload_host_turn=lambda: host,
            player_ids=(player_id,),
            scheduler=scheduler,
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            load_scoreboard_turn=ctx.load_turn,
            query_context=ctx,
            persistence=rows,
            search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
        )
        controller.attach()
        opened.append(controller)
        return _ScoresRow(ctx=ctx, player_id=player_id, rows=rows, controller=controller)

    yield open_row
    for controller in opened:
        controller.detach()
    reset_inference_table_stream_registry_for_tests()


def _record_reschedules(controller, monkeypatch) -> list[int]:
    """Record each player a re-admit reschedules; its dispatch registers nothing."""
    rescheduled: list[int] = []

    def dispatch(player_id: int, _admission) -> AdmissionDispatch:
        rescheduled.append(player_id)
        return AdmissionDispatch()

    monkeypatch.setattr(controller, "dispatch_admission", dispatch)
    return rescheduled


def _no_gaps(row: _ScoresRow) -> None:
    row.put_prior(generation=MARK_GENERATION)
    row.store_row(generation=MARK_GENERATION)


def _prior_fleet_incomplete(row: _ScoresRow) -> None:
    row.put_prior(generation=MARK_GENERATION - 1)
    row.store_row(generation=MARK_GENERATION)


def _no_stored_row(row: _ScoresRow) -> None:
    row.put_prior(generation=MARK_GENERATION)


def _mark_only(row: _ScoresRow) -> None:
    row.put_prior(generation=MARK_GENERATION)
    row.store_row(generation=MARK_GENERATION - 1)


_SCORES_ROW_CLASSES = {
    "no gaps": (_no_gaps, False),
    "prior fleet incomplete": (_prior_fleet_incomplete, True),
    "no stored row": (_no_stored_row, True),
    "mark only": (_mark_only, False),
}


@pytest.mark.parametrize("row_class", list(_SCORES_ROW_CLASSES))
def test_a_scores_readmit_reschedules_exactly_the_rows_a_fresh_connect_schedules(
    open_scores_row, monkeypatch, row_class
):
    """A mark-only row keeps its stored paint: a fresh connect would not recompute it either."""
    set_up, is_scheduled = _SCORES_ROW_CLASSES[row_class]
    row = open_scores_row()
    set_up(row)
    rescheduled = _record_reschedules(row.controller, monkeypatch)

    row.readmit()

    assert isinstance(row.fresh_connect_admission(), ScheduleRowAdmission) is is_scheduled
    assert rescheduled == ([row.player_id] if is_scheduled else [])


def test_a_skip_row_is_not_readmitted(open_scores_row, monkeypatch):
    row = open_scores_row(is_skip=True)
    rescheduled = _record_reschedules(row.controller, monkeypatch)

    row.readmit()

    assert isinstance(row.fresh_connect_admission(), ImmediateRowAdmission)
    assert rescheduled == []


@pytest.mark.parametrize(
    ("row_class", "prelude_type", "evidence_gaps"),
    [
        ("prior fleet incomplete", "stored_row", ["prior_fleet_incomplete"]),
        ("no stored row", "no_stored_row", None),
    ],
)
def test_a_rescheduled_scores_row_is_painted_as_a_fresh_connect_paints_it(
    open_scores_row, row_class, prelude_type, evidence_gaps
):
    set_up, _is_scheduled = _SCORES_ROW_CLASSES[row_class]
    row = open_scores_row()
    set_up(row)

    row.readmit()

    (prelude,) = row.controller.drain_pending_wire_events()
    assert prelude["type"] == prelude_type
    assert prelude.get("evidenceGaps") == evidence_gaps
    assert row.player_id in row.controller.scheduled_rows


@pytest.mark.parametrize("row_class", ["prior fleet incomplete", "no gaps"])
def test_a_readmit_reloads_the_host_turn_once(open_scores_row, row_class):
    """The decision and the reschedule read the one host turn the re-admit reloaded."""
    set_up, _is_scheduled = _SCORES_ROW_CLASSES[row_class]
    row = open_scores_row()
    set_up(row)
    controller = row.controller
    host = controller.turn
    reloads: list[object] = []

    def reload_host_turn():
        reloads.append(host)
        return host

    controller.reload_host_turn = reload_host_turn

    row.readmit()

    assert len(reloads) == 1


def test_a_registered_row_is_readmitted_and_a_cached_one_keeps_its_run(open_scores_row):
    row = open_scores_row()
    _prior_fleet_incomplete(row)
    row.readmit()
    first = row.controller.scheduled_rows[row.player_id]

    row.readmit()

    second = row.controller.scheduled_rows[row.player_id]
    assert second is not first
    assert first.session.cancel_token.is_cancelled()

    row.put_prior(generation=MARK_GENERATION)
    row.readmit()

    assert row.controller.scheduled_rows[row.player_id] is second
    assert not second.session.cancel_token.is_cancelled()


def test_a_reschedule_between_the_decision_and_the_readmit_leaves_one_live_run(
    open_scores_row, monkeypatch
):
    row = open_scores_row()
    _prior_fleet_incomplete(row)
    controller = row.controller
    decide = controller.connect_admission_schedules
    interleaved = []

    def decide_then_reschedule(player_id: int) -> bool:
        schedules = decide(player_id)
        controller.reschedule_player(player_id)
        interleaved.append(controller.scheduled_rows[player_id])
        return schedules

    monkeypatch.setattr(controller, "connect_admission_schedules", decide_then_reschedule)

    row.readmit()

    (concurrent,) = interleaved
    live = controller.scheduled_rows[row.player_id]
    assert live is not concurrent
    assert concurrent.session.cancel_token.is_cancelled()
    assert not live.session.cancel_token.is_cancelled()
    run = controller.scheduler.row_run_for_player(controller.scope, row.player_id)
    assert run is not None and run.run_id == live.session.run_id


def test_a_foreign_run_holding_the_scope_is_replaced_by_the_rows_own_run(open_scores_row):
    row = open_scores_row()
    _prior_fleet_incomplete(row)
    controller = row.controller
    host = controller.turn
    foreign = InferenceRowStreamSession(
        player_id=row.player_id,
        observation=reported_row_observation(score_for_player(host, row.player_id), host),
        turn=host,
        game_id=row.ctx.game_id,
        perspective=row.ctx.perspective,
        turn_number=HOST_TURN,
    )
    controller.scheduler.enqueue_tier_ladder(foreign)
    assert controller.scheduler.row_run_for_player(controller.scope, row.player_id) is not None
    assert row.player_id not in controller.scheduled_rows

    row.readmit()

    installed = controller.scheduled_rows[row.player_id]
    assert foreign.cancel_token.is_cancelled()
    run = controller.scheduler.row_run_for_player(controller.scope, row.player_id)
    assert run is not None and run.run_id == installed.session.run_id


@pytest.mark.allows_contained_callback_errors
def test_a_failed_readmit_then_a_toggle_readmits_the_row_again(open_scores_row, monkeypatch):
    row = open_scores_row()
    _prior_fleet_incomplete(row)
    controller = row.controller
    schedule = controller.schedule_player_row

    def fail_once(player_id, admission):
        monkeypatch.setattr(controller, "schedule_player_row", schedule)
        raise RuntimeError("tier ladder failed")

    monkeypatch.setattr(controller, "schedule_player_row", fail_once)

    row.readmit()

    assert [event["type"] for event in controller.drain_pending_wire_events()] == ["error"]
    assert row.player_id not in controller.scheduled_rows

    row.readmit()

    assert row.player_id in controller.scheduled_rows


@pytest.mark.allows_contained_callback_errors
def test_an_error_row_whose_connect_is_cached_is_left_alone(open_scores_row, monkeypatch):
    row = open_scores_row()
    _prior_fleet_incomplete(row)
    controller = row.controller

    def fail(_player_id, _admission):
        raise RuntimeError("tier ladder failed")

    monkeypatch.setattr(controller, "schedule_player_row", fail)
    row.readmit()
    assert [event["type"] for event in controller.drain_pending_wire_events()] == ["error"]

    row.put_prior(generation=MARK_GENERATION)
    rescheduled = _record_reschedules(controller, monkeypatch)
    row.readmit()

    assert rescheduled == []
    assert controller.drain_pending_wire_events() == []


@dataclass(frozen=True)
class _FleetRow:
    """One fleet row on a real, attached stream at ``HOST_TURN``, with Backfill on."""

    ctx: AnalyticQueryContext
    player_id: int
    controller: FleetTableStreamController

    def store_ledger(self, *, generation: int, turn_evidence: bool, prior_ledger: bool) -> None:
        fleet_persistence(self.ctx).put_ledger(
            self.ctx.game_id,
            self.ctx.perspective,
            HOST_TURN,
            self.player_id,
            replace(
                player_ledger(self.player_id, ship_id=HOST_TURN),
                provenance=FleetMaterializationProvenance(
                    turn_evidence_at_n=turn_evidence,
                    prior_ledger_at_n_minus_1=prior_ledger,
                ),
            ),
            evidence_generation=generation,
        )

    def fresh_connect_admission(self) -> PlayerStreamAdmission:
        controller = self.controller
        return FleetTableStreamConnectPolicy(
            controller=controller,
            scheduler=controller.scheduler,
            stream_token=controller.stream_token,
        ).resolve_admission(self.player_id)


@pytest.fixture
def open_fleet_row(sample_turn):
    """Open a real fleet stream for one player, under a mark at the prior turn."""
    host, ctx = context_at_turn(sample_turn, HOST_TURN)
    enable_backfill_earlier_turns(ctx)
    player_id = inference_target_player_id(host)
    write_evidence_mark(
        fleet_persistence(ctx),
        ctx.game_id,
        ctx.perspective,
        player_id,
        generation=MARK_GENERATION,
        applies_from=PRIOR_TURN,
    )
    controller = FleetTableStreamController(
        scope=FleetTableStreamScope(ctx.game_id, ctx.perspective, HOST_TURN),
        stream_token="backfill-readmit",
        turn=host,
        reload_host_turn=lambda: host,
        player_ids=(player_id,),
        scheduler=FleetTableStreamScheduler(),
        fleet_services=ctx.export_services[FLEET_ANALYTIC_ID],
        persistence=fleet_persistence(ctx),
        query_context=ctx,
    )
    controller.attach()
    yield _FleetRow(ctx=ctx, player_id=player_id, controller=controller)
    controller.detach()
    reset_fleet_table_stream_registry_for_tests()


@pytest.mark.parametrize(
    ("ledger", "evidence_gaps"),
    [
        (None, None),
        ((MARK_GENERATION, True, True), []),
        ((MARK_GENERATION - 1, True, True), ["fleet_history_behind_mark"]),
        ((MARK_GENERATION, False, True), ["this_turn_scoreboard"]),
        ((MARK_GENERATION, True, False), ["prior_fleet_incomplete"]),
    ],
    ids=["no ledger", "no gaps", "behind the mark", "this turn scoreboard", "prior incomplete"],
)
def test_a_fleet_readmit_reschedules_every_row_a_fresh_connect_schedules(
    open_fleet_row, monkeypatch, ledger, evidence_gaps
):
    """Any gap, or no ledger, schedules; the repaint carries the gaps a fresh connect paints."""
    row = open_fleet_row
    if ledger is not None:
        generation, turn_evidence, prior_ledger = ledger
        row.store_ledger(
            generation=generation, turn_evidence=turn_evidence, prior_ledger=prior_ledger
        )
    rescheduled = _record_reschedules(row.controller, monkeypatch)

    _readmit_live_rows(row.ctx.game_id)

    fresh = row.fresh_connect_admission()
    is_scheduled = not isinstance(fresh, CachedCompletePlayerAdmission)
    assert is_scheduled is (evidence_gaps != [])
    assert rescheduled == ([row.player_id] if is_scheduled else [])
    assert fresh.events[0].get("evidenceGaps") == evidence_gaps


def test_an_off_setting_scoreboard_walk_then_a_toggle_registers_one_on_setting_walk(
    sample_turn, request, make_inference_scheduler
):
    """A running off-setting scoreboard does not absorb the on-walk.

    The row is re-admitted after that node is terminal: its own run replaces
    the node with an on-setting one, and the registered plan includes the
    prior fleet.
    """
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=0)
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = inference_target_player_id(host)
    scheduler = make_inference_scheduler()
    scope = InferenceStreamScope(ctx.game_id, ctx.perspective, 10)
    controller = InferenceTableStreamController(
        scope=scope,
        stream_token=scheduler.begin_scope(scope),
        turn=host,
        reload_host_turn=lambda: host,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        load_scoreboard_turn=ctx.load_turn,
        query_context=ctx,
        persistence=ctx.export_services[SCORES_ANALYTIC_ID].persistence,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    controller.attach()

    def cleanup() -> None:
        end_stream_inline(scheduler, controller.scope, controller.stream_token)
        reset_inference_table_stream_registry_for_tests()
        reset_orchestrators_for_tests()
        reset_compute_worker_pool_for_tests(worker_count=1)

    request.addfinalizer(cleanup)
    orchestrator = get_compute_orchestrator()
    scores_scope = shell_scope(ctx, SCORES_ANALYTIC_ID, 10, player_id)
    node = _off_setting_node(scores_scope)
    orchestrator.nodes[scores_scope] = node
    prior = shell_scope(ctx, FLEET_ANALYTIC_ID, 9, player_id)

    started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
    assert orchestrator.nodes[scores_scope] is node
    assert prior not in orchestrator.nodes

    _notify(orchestrator, node, "parked")
    assert orchestrator.nodes[scores_scope] is node
    assert prior not in orchestrator.nodes

    _notify(orchestrator, node, "failed")
    wait_for_readmits(started)

    registered = orchestrator.nodes[scores_scope]
    assert registered is not node
    assert registered.submission_open.backfill_earlier_turns is True
    assert orchestrator.nodes[prior].submission_open.backfill_earlier_turns is True
    assert player_id in controller.scheduled_rows
