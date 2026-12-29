"""A stamped scores persist re-admits the player's failed live fleet rows.

The node state is read when the persist stamps; the re-admit runs on the
background lane, in the persist's one wake after the rows its cascade names.
A bumped persist's rows join that same wake. A re-run whose answer is the same
re-admits the rows a stamp does.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.fleet_table_stream_registry import get_fleet_table_stream_registry
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_registry import (
    get_inference_table_stream_registry,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeNodeRun, ComputeOrchestrator
from api.compute.orchestrator_state import NodeState
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.services.evidence_bump import LiveRowWake, WakeTarget, player_live_walk_rows
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import (
    InferenceRowPersistenceService,
    RerunPersist,
)
from api.services.player_scores_row_sweep import RowsSuperseded
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import SettingsOnlyTurnFacts, turn_settings_from

from tests.off_mode_catch_up_helpers import context_at_turn
from tests.on_walk_helpers import fleet_persistence
from tests.on_walk_live_helpers import LiveStream, attach_stream, bare_orchestrator
from tests.scores_exports_helpers import first_player_id

pytestmark = pytest.mark.usefixtures("no_live_streams")

HOST_TURN = 10
OTHER_PLAYER_ID = 999


class _Persists:
    """Stamped scores persists at ``HOST_TURN``, with their lane work held until ``run_lane``."""

    def __init__(self, ctx, orchestrator: ComputeOrchestrator, player_id: int, monkeypatch):
        self._ctx = ctx
        self._player_id = player_id
        self._lane: list[Callable[[], None]] = []
        monkeypatch.setattr(orchestrator, "run_in_background_lane", self._lane.append)
        self.invalidation = InferenceInvalidationService(
            InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
            fleet_persistence=fleet_persistence(ctx),
            orchestrator=lambda: orchestrator,
            stored_turn_facts=SettingsOnlyTurnFacts(turn_settings_from(ctx.load_turn)),
        )

    def stamp(self) -> None:
        """A walk's scoreboard persist, which always stamps."""
        self.invalidation.on_scores_row_persisted(
            self._ctx.game_id,
            self._ctx.perspective,
            HOST_TURN,
            self._player_id,
            on_walk=True,
            superseded=RowsSuperseded.empty(self._ctx.game_id),
            rerun=None,
        )

    def save_unchanged_rerun(self) -> None:
        self.invalidation.on_scores_row_persisted(
            self._ctx.game_id,
            self._ctx.perspective,
            HOST_TURN,
            self._player_id,
            on_walk=False,
            superseded=RowsSuperseded.empty(self._ctx.game_id),
            rerun=RerunPersist(is_new_evidence=False, run_id="re-run", query_context=self._ctx),
        )

    def bump(self) -> None:
        """An off-walk scoreboard persist with no unconsumed root, which always bumps."""
        self.invalidation.on_scores_row_persisted(
            self._ctx.game_id,
            self._ctx.perspective,
            HOST_TURN,
            self._player_id,
            on_walk=False,
            superseded=RowsSuperseded.empty(self._ctx.game_id),
            rerun=None,
        )

    def run_lane(self) -> None:
        while self._lane:
            self._lane.pop(0)()


def _put_node(
    orchestrator: ComputeOrchestrator,
    ctx,
    turn: int,
    player_id: int,
    state: NodeState,
    analytic_id: str = FLEET_ANALYTIC_ID,
) -> ComputeScope:
    scope = ComputeScope(
        analytic_id=analytic_id,
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=turn,
        player_id=player_id,
    )
    orchestrator.nodes[scope] = ComputeNodeRun(
        scope=scope,
        dependency_scopes=(),
        state=state,
        submission_open=SubmissionOpen(),
    )
    return scope


def _open_fleet_row(ctx, turn: int, player_ids: list[int]) -> LiveStream:
    return attach_stream(
        get_fleet_table_stream_registry(),
        FleetTableStreamScope(ctx.game_id, ctx.perspective, turn),
        None,
        ctx,
        player_ids,
    )


@pytest.fixture
def player_context(sample_turn):
    host, ctx = context_at_turn(sample_turn, 13)
    return ctx, first_player_id(host)


@pytest.mark.parametrize("persist", [_Persists.stamp, _Persists.save_unchanged_rerun])
def test_a_stamp_or_unchanged_rerun_readmits_only_the_failed_fleet_rows_from_its_host_turn(
    player_context, monkeypatch, persist
):
    ctx, player_id = player_context
    orchestrator = bare_orchestrator()
    persists = _Persists(ctx, orchestrator, player_id, monkeypatch)
    states: dict[int, NodeState] = {9: "failed", 11: "complete", 12: "running", 13: "failed"}
    for turn, state in states.items():
        _put_node(orchestrator, ctx, turn, player_id, state)
    failed_at_host_turn = _put_node(orchestrator, ctx, HOST_TURN, player_id, "failed")
    _put_node(orchestrator, ctx, HOST_TURN, OTHER_PLAYER_ID, "failed")
    _put_node(orchestrator, ctx, HOST_TURN, player_id, "failed", SCORES_ANALYTIC_ID)
    fleet_rows = {
        turn: _open_fleet_row(ctx, turn, [player_id, OTHER_PLAYER_ID]) for turn in range(9, 14)
    }
    no_node_row = _open_fleet_row(ctx, 14, [player_id])
    scoreboard = attach_stream(
        get_inference_table_stream_registry(),
        InferenceStreamScope(ctx.game_id, ctx.perspective, HOST_TURN),
        None,
        ctx,
        [player_id],
    )

    persist(persists)
    # A node that completes after the persist read it still gets the re-admit.
    orchestrator.nodes[failed_at_host_turn].state = "complete"
    persists.run_lane()

    assert {turn: row.rescheduled_player_ids for turn, row in fleet_rows.items()} == {
        9: [],
        10: [player_id],
        11: [],
        12: [],
        13: [player_id],
    }
    assert no_node_row.rescheduled_player_ids == []
    assert scoreboard.rescheduled_player_ids == []


def test_a_node_that_fails_after_the_stamp_waits_for_the_next_stamp(player_context, monkeypatch):
    ctx, player_id = player_context
    orchestrator = bare_orchestrator()
    persists = _Persists(ctx, orchestrator, player_id, monkeypatch)
    scope = _put_node(orchestrator, ctx, HOST_TURN, player_id, "running")
    row = _open_fleet_row(ctx, HOST_TURN, [player_id])

    persists.stamp()
    orchestrator.nodes[scope].state = "failed"
    persists.run_lane()

    assert row.rescheduled_player_ids == []

    persists.stamp()
    persists.run_lane()

    assert row.rescheduled_player_ids == [player_id]


def test_a_readmitted_row_that_fails_again_waits_for_a_new_stamp(player_context, monkeypatch):
    ctx, player_id = player_context
    orchestrator = bare_orchestrator()
    persists = _Persists(ctx, orchestrator, player_id, monkeypatch)
    _put_node(orchestrator, ctx, HOST_TURN, player_id, "failed")
    row = _open_fleet_row(ctx, HOST_TURN, [player_id])

    persists.stamp()
    persists.run_lane()
    # The re-admit failed again: the node is still failed, and nothing re-admits it.
    persists.run_lane()

    assert row.rescheduled_player_ids == [player_id]

    persists.stamp()
    persists.run_lane()

    assert row.rescheduled_player_ids == [player_id, player_id]


def _rows_at(ctx, player_id: int, *turns: int) -> tuple[LiveRowWake, ...]:
    by_turn = {
        row.key.turn: row for row in player_live_walk_rows(ctx.game_id, ctx.perspective, player_id)
    }
    return tuple(LiveRowWake(row=by_turn[turn]) for turn in turns)


def _record_wakes(persists: _Persists, monkeypatch) -> list[tuple[WakeTarget, ...]]:
    woken: list[tuple[WakeTarget, ...]] = []
    monkeypatch.setattr(persists.invalidation, "wake", woken.append)
    return woken


def test_one_wake_runs_the_cascade_rows_then_the_stamp_rows_not_in_it(player_context, monkeypatch):
    ctx, player_id = player_context
    orchestrator = bare_orchestrator()
    persists = _Persists(ctx, orchestrator, player_id, monkeypatch)
    for turn in (HOST_TURN, 11):
        _put_node(orchestrator, ctx, turn, player_id, "failed")
        _open_fleet_row(ctx, turn, [player_id])
    _open_fleet_row(ctx, 3, [player_id])
    cascade_wake = _rows_at(ctx, player_id, 3, HOST_TURN)
    monkeypatch.setattr(persists.invalidation, "cascade_superseded", lambda *_: cascade_wake)
    woken = _record_wakes(persists, monkeypatch)

    persists.stamp()
    persists.run_lane()

    assert woken == [_rows_at(ctx, player_id, 3, HOST_TURN, 11)]


def test_the_cascade_wake_is_posted_when_the_stamp_raises(player_context, monkeypatch):
    ctx, player_id = player_context
    orchestrator = bare_orchestrator()
    persists = _Persists(ctx, orchestrator, player_id, monkeypatch)
    _put_node(orchestrator, ctx, HOST_TURN, player_id, "failed")
    _open_fleet_row(ctx, 3, [player_id])
    _open_fleet_row(ctx, HOST_TURN, [player_id])
    cascade_wake = _rows_at(ctx, player_id, 3)
    monkeypatch.setattr(persists.invalidation, "cascade_superseded", lambda *_: cascade_wake)
    woken = _record_wakes(persists, monkeypatch)

    def unreadable_mark(*_):
        raise OSError("mark unreadable")

    monkeypatch.setattr(fleet_persistence(ctx), "evidence_mark", unreadable_mark)

    with pytest.raises(OSError, match="mark unreadable"):
        persists.stamp()
    persists.run_lane()

    assert woken == [cascade_wake]


def test_one_wake_runs_the_cascade_rows_then_the_bump_rows_not_in_it(player_context, monkeypatch):
    ctx, player_id = player_context
    orchestrator = bare_orchestrator()
    persists = _Persists(ctx, orchestrator, player_id, monkeypatch)
    for turn in (3, HOST_TURN, 11):
        _open_fleet_row(ctx, turn, [player_id])
    cascade_wake = _rows_at(ctx, player_id, 3, HOST_TURN)
    monkeypatch.setattr(persists.invalidation, "cascade_superseded", lambda *_: cascade_wake)
    woken = _record_wakes(persists, monkeypatch)
    mark_before = fleet_persistence(ctx).evidence_mark(ctx.game_id, ctx.perspective, player_id)

    persists.bump()
    persists.run_lane()

    mark_after = fleet_persistence(ctx).evidence_mark(ctx.game_id, ctx.perspective, player_id)
    assert mark_after != mark_before
    assert woken == [_rows_at(ctx, player_id, 3, HOST_TURN, 11)]


@pytest.mark.allows_contained_callback_errors
def test_a_failed_bump_mark_write_still_posts_its_rows_in_the_one_wake(player_context, monkeypatch):
    ctx, player_id = player_context
    orchestrator = bare_orchestrator()
    persists = _Persists(ctx, orchestrator, player_id, monkeypatch)
    for turn in (3, HOST_TURN):
        _open_fleet_row(ctx, turn, [player_id])
    cascade_wake = _rows_at(ctx, player_id, 3)
    monkeypatch.setattr(persists.invalidation, "cascade_superseded", lambda *_: cascade_wake)
    woken = _record_wakes(persists, monkeypatch)

    def unwritable_mark(*_args, **_kwargs):
        raise OSError("mark unwritable")

    monkeypatch.setattr(
        fleet_persistence(ctx), "invalidate_player_ledgers_from_turn", unwritable_mark
    )

    with pytest.raises(OSError, match="mark unwritable"):
        persists.bump()
    persists.run_lane()

    assert woken == [_rows_at(ctx, player_id, 3, HOST_TURN)]
