"""Live on-walk re-admission: players re-admit independently, one pending waiter per player."""

from __future__ import annotations

import gc
import logging
import threading
import weakref
from concurrent.futures import FIRST_COMPLETED, wait
from dataclasses import replace

from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.fleet_table_stream_registry import (
    get_fleet_table_stream_registry,
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet_walk_analytics import FLEET_WALK_ANALYTIC_IDS, FLEET_WALK_READMIT_ORDER
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_registry import (
    get_inference_table_stream_registry,
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.on_walk_live import _pending_on_walks, submit_on_walks_for_live_streams
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeNodeRun, ComputeOrchestrator
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.serialization.backfill_earlier_turns import (
    backfill_earlier_turns_document,
    backfill_earlier_turns_store_key,
)
from api_test_support.export_chain_test_fixtures import enable_backfill_earlier_turns

from tests.off_mode_catch_up_helpers import context_at_turn
from tests.on_walk_live_helpers import (
    READMIT_TIMEOUT_SECONDS,
    LiveStream,
    attach_stream,
    bare_orchestrator,
    roster_player_ids,
    wait_for_readmits,
)
from tests.scores_exports_helpers import first_player_id


def _store_backfill(ctx, enabled: bool) -> None:
    ctx.export_services[FLEET_ANALYTIC_ID].persistence._storage.put(
        backfill_earlier_turns_store_key(ctx.game_id),
        backfill_earlier_turns_document(enabled),
    )


def _off_setting_fleet_blocker(orchestrator, ctx, player_id: int) -> ComputeNodeRun:
    scope = ComputeScope(
        analytic_id=FLEET_ANALYTIC_ID,
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=9,
        player_id=player_id,
    )
    node = ComputeNodeRun(
        scope=scope,
        dependency_scopes=(),
        state="running",
        submission_open=SubmissionOpen(open_turn=10, backfill_earlier_turns=False),
    )
    orchestrator.nodes[scope] = node
    return node


def _finish(orchestrator, node: ComputeNodeRun, state: str) -> None:
    node.state = state
    orchestrator.observers.notify_scope_outcome(node)
    orchestrator.observers.drain_post_lock_callbacks()


def _attach_fleet_stream(host, ctx, player_ids: list[int]) -> LiveStream:
    return attach_stream(
        get_fleet_table_stream_registry(),
        FleetTableStreamScope(ctx.game_id, ctx.perspective, 10),
        host,
        ctx,
        player_ids,
    )


def _fail_readmit_for(stream: LiveStream, monkeypatch, failing_player_id: int) -> None:
    record = stream.readmit_player

    def readmit_player(player_id: int) -> None:
        if player_id == failing_player_id:
            raise RuntimeError("mark write failed")
        record(player_id)

    monkeypatch.setattr(stream, "readmit_player", readmit_player)


def _error_records_for(caplog, game_id: int, player_id: int) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and f"game {game_id}" in record.getMessage()
        and f"player {player_id}" in record.getMessage()
    ]


def test_one_failing_player_is_logged_and_the_others_still_readmit(
    sample_turn, monkeypatch, caplog
):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_ids = roster_player_ids(host)
    failing = player_ids[0]
    stream = _attach_fleet_stream(host, ctx, player_ids)
    _fail_readmit_for(stream, monkeypatch, failing)
    try:
        with caplog.at_level(logging.ERROR):
            wait_for_readmits(
                submit_on_walks_for_live_streams(ctx.game_id, orchestrator=bare_orchestrator())
            )
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert set(stream.readmitted_player_ids) == set(player_ids[1:])
    assert _error_records_for(caplog, ctx.game_id, failing)


def test_an_on_walk_readmit_may_fetch_turns_on_its_own_thread(sample_turn, monkeypatch, caplog):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = roster_player_ids(host)[0]
    stream = _attach_fleet_stream(host, ctx, [player_id])
    orchestrator = bare_orchestrator()
    fetch_threads: list[str] = []

    def readmit_player(_player_id: int) -> None:
        # A chain fill with holes asks for the permission before its first fetch.
        orchestrator.observers.require_turn_fetch_permit()
        fetch_threads.append(threading.current_thread().name)

    monkeypatch.setattr(stream, "readmit_player", readmit_player)
    try:
        with caplog.at_level(logging.ERROR):
            wait_for_readmits(
                submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
            )
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert fetch_threads == [f"on-walk-submit-{ctx.game_id}-{ctx.perspective}-{player_id}"]
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []


def test_an_on_walk_readmit_may_fetch_the_opening_turn_inline(sample_turn, monkeypatch):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = roster_player_ids(host)[0]
    stream = _attach_fleet_stream(host, ctx, [player_id])
    orchestrator = bare_orchestrator()
    may_fetch: list[bool] = []

    def readmit_player(_player_id: int) -> None:
        may_fetch.append(orchestrator.may_fetch_opening_turn())

    monkeypatch.setattr(stream, "readmit_player", readmit_player)
    try:
        wait_for_readmits(submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator))
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert may_fetch == [True]
    assert not orchestrator.may_fetch_opening_turn()


def test_a_slow_player_holds_neither_the_caller_nor_another_player(sample_turn, monkeypatch):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    slow, other = roster_player_ids(host)[:2]
    stream = _attach_fleet_stream(host, ctx, [slow, other])
    release = threading.Event()
    record = stream.readmit_player

    def readmit_player(player_id: int) -> None:
        if player_id == slow:
            assert release.wait(timeout=READMIT_TIMEOUT_SECONDS)
        record(player_id)

    monkeypatch.setattr(stream, "readmit_player", readmit_player)
    try:
        started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=bare_orchestrator())
        try:
            finished, still_running = wait(
                started, timeout=READMIT_TIMEOUT_SECONDS, return_when=FIRST_COMPLETED
            )
            assert len(finished) == 1 and len(still_running) == 1
            assert stream.readmitted_player_ids == [other]
        finally:
            release.set()
        wait_for_readmits(started)
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert set(stream.readmitted_player_ids) == {slow, other}


def test_a_players_scoreboard_row_is_readmitted_before_its_fleet_row(sample_turn, monkeypatch):
    """Fleet's graft of the scoreboard at its turn joins the scoreboard run, not races it."""
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    # Attach fleet first, so registry order would put fleet first.
    streams = {
        FLEET_ANALYTIC_ID: _attach_fleet_stream(host, ctx, [player_id]),
        SCORES_ANALYTIC_ID: attach_stream(
            get_inference_table_stream_registry(),
            InferenceStreamScope(ctx.game_id, ctx.perspective, 10),
            host,
            ctx,
            [player_id],
        ),
    }
    order: list[str] = []
    for analytic_id, stream in streams.items():
        monkeypatch.setattr(
            stream,
            "readmit_player",
            lambda _player_id, analytic_id=analytic_id: order.append(analytic_id),
        )
    try:
        wait_for_readmits(
            submit_on_walks_for_live_streams(ctx.game_id, orchestrator=bare_orchestrator())
        )
    finally:
        reset_fleet_table_stream_registry_for_tests()
        reset_inference_table_stream_registry_for_tests()

    assert order == [SCORES_ANALYTIC_ID, FLEET_ANALYTIC_ID]


def test_the_readmit_order_names_every_walk_analytic_once():
    assert sorted(FLEET_WALK_READMIT_ORDER) == sorted(FLEET_WALK_ANALYTIC_IDS)


def test_a_failing_deferred_readmit_is_logged_and_does_not_escape_the_drain(
    sample_turn, monkeypatch, caplog
):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    stream = _attach_fleet_stream(host, ctx, [player_id])
    _fail_readmit_for(stream, monkeypatch, player_id)
    orchestrator = bare_orchestrator()
    node = _off_setting_fleet_blocker(orchestrator, ctx, player_id)
    try:
        started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        with caplog.at_level(logging.ERROR):
            _finish(orchestrator, node, "complete")
            wait_for_readmits(started)
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert stream.readmitted_player_ids == []
    assert _error_records_for(caplog, ctx.game_id, player_id)


def test_an_off_setting_walk_then_a_toggle_readmits_once_after_the_walk_ends(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    stream = _attach_fleet_stream(host, ctx, [player_id])
    orchestrator = bare_orchestrator()
    node = _off_setting_fleet_blocker(orchestrator, ctx, player_id)
    try:
        started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        assert stream.readmitted_player_ids == []
        _finish(orchestrator, node, "complete")
        wait_for_readmits(started)
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert stream.readmitted_player_ids == [player_id]


def test_on_off_on_while_blocked_readmits_each_shell_once_on_the_latest_stream(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    registry = get_fleet_table_stream_registry()
    scope = FleetTableStreamScope(ctx.game_id, ctx.perspective, 10)
    first_stream = attach_stream(registry, scope, host, ctx, [player_id])
    orchestrator = bare_orchestrator()
    node = _off_setting_fleet_blocker(orchestrator, ctx, player_id)
    latest_ctx = replace(ctx)
    try:
        first_started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        _store_backfill(ctx, False)
        _store_backfill(ctx, True)
        latest_stream = attach_stream(registry, scope, host, latest_ctx, [player_id])
        latest_started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        assert latest_started == first_started
        assert first_stream.readmitted_player_ids == []
        assert latest_stream.readmitted_player_ids == []

        _finish(orchestrator, node, "complete")
        wait_for_readmits(latest_started)
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert latest_stream.readmitted_player_ids == [player_id]
    assert first_stream.readmitted_player_ids == []


def test_a_deduplicated_waiter_skips_when_the_setting_turned_off_and_then_lets_go(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    stream = _attach_fleet_stream(host, ctx, [player_id])
    orchestrator = bare_orchestrator()
    first_blocker = _off_setting_fleet_blocker(orchestrator, ctx, player_id)
    try:
        first_started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        _store_backfill(ctx, False)
        _finish(orchestrator, first_blocker, "complete")
        wait_for_readmits(first_started)
        assert stream.readmitted_player_ids == []

        _store_backfill(ctx, True)
        second_blocker = _off_setting_fleet_blocker(orchestrator, ctx, player_id)
        second_started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        assert stream.readmitted_player_ids == []
        _finish(orchestrator, second_blocker, "failed")
        wait_for_readmits(second_started)
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert stream.readmitted_player_ids == [player_id]


def _pending_players(orchestrator: ComputeOrchestrator) -> set[int]:
    return {player.player_id for player in _pending_on_walks(orchestrator).waiters}


def test_pending_waiters_belong_to_their_orchestrator_and_end_when_they_finish(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    stream = _attach_fleet_stream(host, ctx, [player_id])
    first = bare_orchestrator()
    second = bare_orchestrator()
    first_blocker = _off_setting_fleet_blocker(first, ctx, player_id)
    second_blocker = _off_setting_fleet_blocker(second, ctx, player_id)
    try:
        first_started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=first)
        second_started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=second)
        assert _pending_players(first) == {player_id}
        assert _pending_players(second) == {player_id}

        _finish(first, first_blocker, "complete")
        wait_for_readmits(first_started)
        assert _pending_players(first) == set()
        assert _pending_players(second) == {player_id}
        assert stream.readmitted_player_ids == [player_id]

        _finish(second, second_blocker, "complete")
        wait_for_readmits(second_started)
    finally:
        reset_fleet_table_stream_registry_for_tests()

    assert _pending_players(second) == set()
    assert stream.readmitted_player_ids == [player_id, player_id]


def test_a_pending_waiter_does_not_outlive_an_abandoned_orchestrator(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    stream = _attach_fleet_stream(host, ctx, [player_id])
    orchestrator = bare_orchestrator()
    # A live scheduler's controller holds the process orchestrator, so the
    # waiter's shells reach the orchestrator strongly.
    stream.orchestrator = orchestrator
    _off_setting_fleet_blocker(orchestrator, ctx, player_id)
    try:
        started = submit_on_walks_for_live_streams(ctx.game_id, orchestrator=orchestrator)
        (waiter,) = _pending_on_walks(orchestrator).waiters.values()
    finally:
        reset_fleet_table_stream_registry_for_tests()
    abandoned = weakref.ref(orchestrator)
    abandoned_waiter = weakref.ref(waiter)
    del orchestrator, stream, waiter
    gc.collect()

    assert abandoned() is None
    assert abandoned_waiter() is None
    assert not started[0].done()
