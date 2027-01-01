"""A connect's admission submit: paint first, then submit in place or on the lane.

Connect yields each row's paint before it runs the row's admission submit. The
submit runs on the stream's thread, or, when its chain fill must fetch turns,
again on the orchestrator's background lane, where it registers once; a fill
that fails there closes the row with an error terminal and releases its run.
A re-admit whose accept defers from inside a lane drain fills in a later
top-level lane item. Each stream (fleet and scores) runs on the real process
orchestrator with no workers, and its chain fill is scripted.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import pytest
from api.analytics.export_turn_fill import DependencyChainFillError
from api.analytics.fleet import fleet_table_stream_registry
from api.analytics.fleet.fleet_table_stream_rows import (
    iter_fleet_table_stream_events,
)
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.military_score_inference import inference_table_stream_registry
from api.analytics.military_score_inference.inference_stream_rows import (
    iter_scores_table_inference_events,
)
from api.compute import ComputeOrchestrator
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator, reset_orchestrators_for_tests
from api.models.game import TurnInfo
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api.streaming.table_stream.controller_base import TableStreamControllerBase
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.compute_dag_test_helpers import walk_without_fill
from tests.compute_orchestrator_fixtures import LANE_FILL_WAIT_SECONDS, run_in_a_post_lock_drain
from tests.fleet_table_stream_test_helpers import query_context_for_fleet_services
from tests.scores_exports_helpers import minimal_stream_query_context
from tests.scores_row_lifecycle_test_helpers import (
    _patch_scores_dag_without_fleet_deps,
    stream_scope,
)
from tests.table_stream_test_helpers import end_stream_inline

GAME_ID = 628580
PERSPECTIVE = 1
CONSUMER_THREAD_NAME = "table-stream-consumer"
LANE = BACKGROUND_LANE_THREAD_NAME

_CHAIN_FILL_ERROR = DependencyChainFillError(
    "turn 5 could not be fetched",
    reason="turn_fetch_failed",
    missing_turn=5,
    client_detail="Turn 5 could not be loaded.",
)


@dataclass(frozen=True)
class _OpenedStream:
    """One analytic's stream for one player: its events, its controller and its scheduler's runs."""

    events: Iterator[dict[str, object]]
    controller: Callable[[], TableStreamControllerBase]
    registered_run_ids: Callable[[], tuple[str, ...]]
    end: Callable[[], None]


@dataclass
class _StreamConnect:
    """One player's table stream, consumed on its own thread into ``log``.

    ``log`` interleaves the stream's events, as ("event", type, player id),
    with the scripted fills, as ("fill", thread name), in the order they happen.
    """

    orchestrator: ComputeOrchestrator
    player_id: int
    open_stream: Callable[[], _OpenedStream]
    log: list[tuple[object, ...]] = field(default_factory=list)
    root_registrations: int = 0
    consumer: threading.Thread | None = None
    opened: _OpenedStream | None = None

    def script_fill(self, fill: Callable[[int, Callable[[], None]], None], monkeypatch) -> None:
        """Replace the chain fill with ``fill(call number, before_fetch)``, logging each call."""
        calls = [0]

        def prepare(*args, before_fetch, **kwargs):
            calls[0] += 1
            fill(calls[0], before_fetch)
            self.log.append(("fill", threading.current_thread().name))
            return walk_without_fill(*args, **kwargs)

        monkeypatch.setattr(
            "api.compute.orchestrator_submission.prepare_dependency_chain_turns", prepare
        )

    def connect(self) -> None:
        opened = self.open_stream()
        self.opened = opened

        def consume() -> None:
            for event in opened.events:
                self.log.append(("event", event.get("type"), event.get("playerId")))

        self.consumer = threading.Thread(target=consume, name=CONSUMER_THREAD_NAME, daemon=True)
        self.consumer.start()

    def stream(self) -> _OpenedStream:
        assert self.opened is not None
        return self.opened

    def wait_for(self, entry: Callable[[tuple[object, ...]], bool]) -> None:
        deadline = time.monotonic() + LANE_FILL_WAIT_SECONDS
        while not any(entry(logged) for logged in list(self.log)):
            assert time.monotonic() < deadline, f"not logged: {self.log}"
            time.sleep(0.01)
        assert self.orchestrator.drain_background_lane(timeout=LANE_FILL_WAIT_SECONDS)

    def end(self) -> None:
        self.stream().end()
        assert self.consumer is not None
        self.consumer.join(timeout=LANE_FILL_WAIT_SECONDS)
        assert not self.consumer.is_alive()

    def fills(self) -> list[tuple[object, ...]]:
        return [entry for entry in self.log if entry[0] == "fill"]

    def player_events(self, event_type: str) -> list[tuple[object, ...]]:
        return [
            entry
            for entry in self.log
            if entry[0] == "event" and entry[2] == self.player_id and entry[1] == event_type
        ]

    def first_event_index(self, event_type: str | None = None) -> int:
        return next(
            index
            for index, entry in enumerate(self.log)
            if entry[0] == "event"
            and entry[2] == self.player_id
            and (event_type is None or entry[1] == event_type)
        )


def _open_fleet_stream(
    sample_turn: TurnInfo, player_id: int, monkeypatch, make_fleet_table_stream_scheduler
) -> Callable[[], _OpenedStream]:
    scheduler = make_fleet_table_stream_scheduler()
    scope = FleetTableStreamScope(
        game_id=GAME_ID, perspective=PERSPECTIVE, turn_number=sample_turn.settings.turn
    )

    def controller() -> TableStreamControllerBase:
        found = fleet_table_stream_registry.controller_for_scope(scope)
        assert found is not None
        return found

    def open_stream() -> _OpenedStream:
        services = build_ephemeral_fleet_compute_services(
            sample_turn,
            persistence=memory_fleet_persistence(),
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            scope_views=PROCESS_SCOPE_NODE_VIEWS,
        )
        return _OpenedStream(
            events=iter_fleet_table_stream_events(
                sample_turn,
                (player_id,),
                reload_host_turn=lambda: sample_turn,
                game_id=GAME_ID,
                perspective=PERSPECTIVE,
                fleet_services=services,
                persistence=services.persistence,
                scheduler=scheduler,
                query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
            ),
            controller=controller,
            registered_run_ids=lambda: tuple(scheduler._runs),
            end=lambda: end_stream_inline(scheduler, scope, controller().stream_token),
        )

    return open_stream


def _open_scores_stream(
    sample_turn: TurnInfo, player_id: int, monkeypatch, make_inference_scheduler
) -> Callable[[], _OpenedStream]:
    scheduler = make_inference_scheduler()
    scope = stream_scope(sample_turn)
    _patch_scores_dag_without_fleet_deps(monkeypatch)

    def controller() -> TableStreamControllerBase:
        found = inference_table_stream_registry.controller_for_scope(scope)
        assert found is not None
        return found

    def open_stream() -> _OpenedStream:
        return _OpenedStream(
            events=iter_scores_table_inference_events(
                sample_turn,
                (player_id,),
                reload_host_turn=lambda: sample_turn,
                game_id=GAME_ID,
                perspective=PERSPECTIVE,
                persistence=InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
                scheduler=scheduler,
                query_context=minimal_stream_query_context(sample_turn),
                search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
            ),
            controller=controller,
            registered_run_ids=lambda: tuple(scheduler._runs),
            end=lambda: end_stream_inline(scheduler, scope, controller().stream_token),
        )

    return open_stream


def _reset_stream_registries() -> None:
    fleet_table_stream_registry.reset_fleet_table_stream_registry_for_tests()
    inference_table_stream_registry.reset_inference_table_stream_registry_for_tests()


@pytest.fixture(params=["fleet", "scores"])
def stream_connect(
    request,
    sample_turn,
    monkeypatch,
    make_fleet_table_stream_scheduler,
    make_inference_scheduler,
) -> Iterator[_StreamConnect]:
    _reset_stream_registries()
    reset_orchestrators_for_tests()
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = get_compute_orchestrator(worker_pool=pool)
    player_id = sample_turn.scores[0].ownerid
    if request.param == "fleet":
        open_stream = _open_fleet_stream(
            sample_turn, player_id, monkeypatch, make_fleet_table_stream_scheduler
        )
    else:
        open_stream = _open_scores_stream(
            sample_turn, player_id, monkeypatch, make_inference_scheduler
        )
    built = _StreamConnect(orchestrator=orchestrator, player_id=player_id, open_stream=open_stream)
    real_apply = orchestrator._apply_root_registration

    def counting_apply(compute_request, bundle, registration):
        built.root_registrations += 1
        return real_apply(compute_request, bundle, registration)

    monkeypatch.setattr(orchestrator, "_apply_root_registration", counting_apply)
    yield built
    _reset_stream_registries()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)


def _fill_in_place(_call: int, _before_fetch: Callable[[], None]) -> None:
    return None


def _fill_needing_a_fetch(_call: int, before_fetch: Callable[[], None]) -> None:
    before_fetch()


@pytest.mark.parametrize(
    ("fill", "fill_thread"),
    [(_fill_in_place, CONSUMER_THREAD_NAME), (_fill_needing_a_fetch, LANE)],
    ids=["in_place", "deferred_to_the_lane"],
)
def test_connect_yields_a_rows_paint_before_its_submit_registers_it_once(
    stream_connect, monkeypatch, fill, fill_thread
):
    stream_connect.script_fill(fill, monkeypatch)

    stream_connect.connect()
    stream_connect.wait_for(lambda entry: entry[0] == "fill")
    stream_connect.end()

    [fill_index] = [index for index, entry in enumerate(stream_connect.log) if entry[0] == "fill"]
    assert stream_connect.first_event_index() < fill_index
    assert stream_connect.fills() == [("fill", fill_thread)]
    assert stream_connect.root_registrations == 1


@pytest.mark.allows_contained_callback_errors
def test_a_connect_fill_that_fails_on_the_lane_closes_the_row_and_releases_its_run(
    stream_connect, monkeypatch
):
    def defer_then_fail(call: int, before_fetch: Callable[[], None]) -> None:
        before_fetch()
        assert call == 2
        raise _CHAIN_FILL_ERROR

    stream_connect.script_fill(defer_then_fail, monkeypatch)
    stream_connect.connect()
    stream_connect.wait_for(lambda entry: entry[:3] == ("event", "error", stream_connect.player_id))
    registered_run_ids = stream_connect.stream().registered_run_ids()
    stream_connect.end()

    assert stream_connect.first_event_index() < stream_connect.first_event_index("error")
    assert stream_connect.fills() == []
    assert registered_run_ids == ()
    assert stream_connect.root_registrations == 0


def test_a_readmit_accept_deferred_inside_a_lane_drain_fills_in_a_later_lane_item(
    stream_connect, monkeypatch
):
    def fetch_after_the_connect(call: int, before_fetch: Callable[[], None]) -> None:
        if call > 1:
            before_fetch()

    stream_connect.script_fill(fetch_after_the_connect, monkeypatch)
    stream_connect.connect()
    stream_connect.wait_for(lambda entry: entry[0] == "fill")
    controller = stream_connect.stream().controller()
    orchestrator = stream_connect.orchestrator

    def lane_item_with_a_drain() -> None:
        run_in_a_post_lock_drain(
            orchestrator,
            lambda: stream_connect.log.append(
                ("readmitted", controller.reschedule_player(stream_connect.player_id))
            ),
        )
        stream_connect.log.append(("lane item ends",))

    orchestrator.run_in_background_lane(lane_item_with_a_drain)
    stream_connect.wait_for(lambda entry: entry == ("fill", LANE))
    stream_connect.end()

    assert stream_connect.fills() == [("fill", CONSUMER_THREAD_NAME), ("fill", LANE)]
    assert stream_connect.log.index(("readmitted", True)) < stream_connect.log.index(
        ("lane item ends",)
    )
    assert stream_connect.log.index(("lane item ends",)) < stream_connect.log.index(("fill", LANE))
    assert stream_connect.player_events("error") == []
