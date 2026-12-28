"""The production fleet and scores DAG on the real service stack, for compute thread tests.

The harness runs the real service stack (a memory backend, a fake Planets.nu
client, the stack's turn-stored hook) on the process orchestrator, whose pool
has no workers: ``run_recorded`` runs the queued steps on the test thread in
pick order, each completion draining there. Backfill earlier turns is on, so
fleet and scores scopes ensure the prior final fleet. ``open_stream`` opens a
real scores table stream at the stream turn for one player. ``search_effort_level`` is
the game's level as the service reads it, so a test sets it before it opens a stream.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from api.analytics.fleet.evidence_mark_store import FleetEvidenceMarkStore
from api.analytics.fleet.fleet_table_stream_registry import (
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    controller_for_scope,
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.military_score_inference.search_effort import (
    DEFAULT_SEARCH_EFFORT_LEVEL,
    SearchEffortLevel,
)
from api.compute import ComputeOrchestrator, ComputeRequest
from api.compute.pools import ComputeWorkerPool, reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator
from api.compute.scope import ComputeScope
from api.errors import NotFoundError
from api.serialization.backfill_earlier_turns import (
    backfill_earlier_turns_document,
    backfill_earlier_turns_store_key,
)
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.controller_base import TableStreamControllerBase

from tests.scores_exports_helpers import inference_target_player_id
from tests.table_stream_test_helpers import end_stream_inline
from tests.turn_stored_harness_helpers import (
    GAME_ID,
    PERSPECTIVE,
    USERNAME,
    StoredGame,
    TurnSource,
    build_stored_game,
)

STREAM_TURN = 6
WAIT_SECONDS = 20.0


@dataclass
class ScoresStream:
    """A real scores table stream at the stream turn, consumed on its own thread."""

    events: list[dict[str, object]] = field(default_factory=list)
    thread: threading.Thread | None = None

    def terminals_after(self, start: int) -> list[dict[str, object]]:
        return [
            event for event in self.events[start:] if event.get("type") in {"complete", "error"}
        ]


@dataclass
class ProductionDag:
    game: StoredGame
    pool: ComputeWorkerPool
    orchestrator: ComputeOrchestrator
    player_id: int
    search_effort_level: SearchEffortLevel = DEFAULT_SEARCH_EFFORT_LEVEL
    stream: ScoresStream = field(default_factory=ScoresStream)
    executed_steps: list[tuple[ComputeScope, str]] = field(default_factory=list)

    @property
    def scores_scheduler(self) -> InferenceRowScheduler:
        return self.game.query_context(STREAM_TURN).export_services["scores"].scheduler

    @property
    def fleet(self) -> FleetSnapshotPersistenceService:
        return self.game.query_context(STREAM_TURN).export_services["fleet"].persistence

    @property
    def scores_rows(self) -> InferenceRowPersistenceService:
        return self.game.query_context(STREAM_TURN).export_services["scores"].persistence

    def set_backfill_earlier_turns(self, enabled: bool) -> None:
        self.game.storage.put(
            backfill_earlier_turns_store_key(GAME_ID), backfill_earlier_turns_document(enabled)
        )

    def scope(self, analytic_id: str, turn: int) -> ComputeScope:
        return ComputeScope(
            analytic_id=analytic_id,
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            turn=turn,
            player_id=self.player_id,
        )

    def request(self, analytic_id: str, turn: int) -> ComputeRequest:
        return ComputeRequest(
            ctx=self.game.query_context(turn), scope=self.scope(analytic_id, turn)
        )

    def open_stream(self) -> None:
        """Open the stream as the SPA does, and wait until its row has a node."""
        events = self.game.stack.analytics.iter_scores_table_inference_stream(
            GAME_ID, PERSPECTIVE, STREAM_TURN, (self.player_id,), username=USERNAME
        )
        self.stream.events.append(next(events))

        def consume() -> None:
            try:
                for event in events:
                    self.stream.events.append(event)
            finally:
                events.close()

        self.stream.thread = threading.Thread(target=consume, name="scores-stream", daemon=True)
        self.stream.thread.start()
        wait_until(lambda: self.scope("scores", STREAM_TURN) in self.orchestrator.nodes)

    @property
    def controller(self) -> InferenceTableStreamController:
        controller = controller_for_scope(InferenceStreamScope(GAME_ID, PERSPECTIVE, STREAM_TURN))
        assert controller is not None
        return controller

    def end_stream_once_its_row_is_read(self) -> None:
        """End the stream once its row's terminal is read and nothing is pending; join it.

        Call once compute is idle, so nothing further can reach the stream. The
        stream closes a run as it reads the run's terminal, and yields every
        pending event it has taken before it checks whether the stream is still
        open. So after the consumer thread ends, ``events`` holds everything the
        stream read.
        """
        controller = self.controller
        assert self.player_id in controller.scheduled_rows
        wait_until_scheduled_rows_are_read(controller)
        end_stream_inline(self.scores_scheduler, controller.scope, controller.stream_token)
        assert self.stream.thread is not None
        self.stream.thread.join(timeout=WAIT_SECONDS)
        assert not self.stream.thread.is_alive(), "the stream consumer did not end with the stream"

    def bound_run_id(self) -> str:
        return self.controller.scheduled_rows[self.player_id].session.run_id

    def run_recorded(self, *, hold: Callable[[ComputeScope, str], bool] = lambda *_: False) -> None:
        """Run queued steps on this thread until none is left but the held ones."""
        held = []
        while (picked := self.pool.take_next_item_for_tests()) is not None:
            if hold(picked.item.scope, picked.item.step_kind):
                held.append(picked.item)
                continue
            self.executed_steps.append((picked.item.scope, picked.item.step_kind))
            self.pool._execute_item(picked)
        for item in held:
            self.pool.enqueue_for_tests(item)

    def run_until(self, thread: threading.Thread) -> None:
        """Run queued steps until ``thread`` (waiting on them) ends, then until idle."""
        deadline = time.monotonic() + WAIT_SECONDS
        while thread.is_alive() and time.monotonic() < deadline:
            self.run_recorded()
            thread.join(timeout=0.01)
        assert not thread.is_alive()
        self.run_recorded()

    def hold_the_stream_row_tier_solve(self) -> None:
        """Run everything but the stream row's own solve, so its old run is still running."""
        stream_scope = self.scope("scores", STREAM_TURN)
        self.run_recorded(hold=lambda scope, step_kind: scope == stream_scope)
        assert self.orchestrator.nodes[stream_scope].state == "running"

    def is_mark_stored(self) -> bool:
        """Whether the player's mark is stored, read past any assumed mark."""
        try:
            self.game.storage.get(FleetEvidenceMarkStore.key(GAME_ID, PERSPECTIVE, self.player_id))
        except NotFoundError:
            return False
        return True


def wait_until(predicate: Callable[[], bool], failure: str = "condition not met") -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not predicate():
        assert time.monotonic() < deadline, f"{failure} within {WAIT_SECONDS}s"
        time.sleep(0.01)


def are_scheduled_rows_read(controller: TableStreamControllerBase) -> bool:
    """Whether the stream has read every scheduled run's terminal and taken every pending event.

    The stream closes a run's drain as it takes the run's terminal, before it
    yields it, so the consumer may not have the terminal yet; ending the stream
    and joining its consumer delivers it.
    """
    return (
        all(stream_drain.is_closed(run_id) for run_id in controller.scheduled_run_ids())
        and not controller.pending_wire_events
    )


def wait_until_scheduled_rows_are_read(controller: TableStreamControllerBase) -> None:
    """Wait until the stream has read every scheduled run's terminal and taken every event."""
    wait_until(
        lambda: are_scheduled_rows_read(controller),
        "the stream never read its scheduled runs' terminals",
    )


def build_production_dag(
    sample_turn, monkeypatch, *, accelerated_turns: int | None = None
) -> Iterator[ProductionDag]:
    """Yield the harness at the stream turn with Backfill earlier turns on; tear it down after.

    A test module's ``dag`` fixture yields from it. ``accelerated_turns`` replaces the
    sample game's accelerated start, whose last turn is the first reliable one.
    """
    reset_inference_table_stream_registry_for_tests()
    reset_fleet_table_stream_registry_for_tests()
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = get_compute_orchestrator(worker_pool=pool)
    turns = TurnSource(
        sample_turn,
        accelerated_turns=(
            sample_turn.settings.acceleratedturns
            if accelerated_turns is None
            else accelerated_turns
        ),
        quiet_scoreboard=True,
    )
    game = build_stored_game(turns, monkeypatch)
    game.store_turns(range(1, STREAM_TURN + 1))
    built = ProductionDag(
        game=game,
        pool=pool,
        orchestrator=orchestrator,
        player_id=inference_target_player_id(turns.turn_at(STREAM_TURN)),
    )
    monkeypatch.setattr(
        game.stack.analytics, "_search_effort_level", lambda _game_id: built.search_effort_level
    )
    built.set_backfill_earlier_turns(True)
    yield built
    reset_inference_table_stream_registry_for_tests()
    reset_fleet_table_stream_registry_for_tests()
    game.stack.analytics.shutdown_background_workers()
    if built.stream.thread is not None:
        built.stream.thread.join(timeout=2.0)
