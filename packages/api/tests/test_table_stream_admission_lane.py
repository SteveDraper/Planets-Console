"""A connect's admission submit: paint first, then submit in place or on the lane.

Connect yields each row's paint before it runs the row's admission submit. The
submit runs on the stream's thread, or, when its chain fill must fetch turns,
again on the orchestrator's background lane, where it registers once; a fill
that fails there closes the row with an error terminal and releases its run.
The fleet stream here runs on the real process orchestrator with no workers,
and its chain fill is scripted.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import pytest
from api.analytics.export_turn_fill import DependencyChainFillError
from api.analytics.fleet.compute_services import build_ephemeral_fleet_compute_services
from api.analytics.fleet.fleet_table_stream_registry import (
    controller_for_scope,
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.fleet_table_stream_rows import (
    SchedulePlayerAdmission,
    iter_fleet_table_stream_events,
)
from api.analytics.fleet.fleet_table_stream_scheduler import FleetTableStreamScheduler
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.compute import ComputeOrchestrator
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator, reset_orchestrators_for_tests
from api.models.game import TurnInfo

from tests.compute_orchestrator_fixtures import LANE_FILL_WAIT_SECONDS
from tests.export_chain_test_fixtures import memory_fleet_persistence
from tests.fleet_table_stream_test_helpers import query_context_for_fleet_services
from tests.table_stream_test_helpers import end_stream_inline

GAME_ID = 628580
PERSPECTIVE = 1
CONSUMER_THREAD_NAME = "fleet-stream"

_CHAIN_FILL_ERROR = DependencyChainFillError(
    "turn 5 could not be fetched", reason="turn_fetch_failed", missing_turn=5
)


@dataclass
class _FleetConnect:
    """One player's fleet stream, consumed on its own thread into ``log``.

    ``log`` interleaves the stream's events, as ("event", type, player id),
    with the scripted fills, as ("fill", thread name), in the order they happen.
    """

    sample_turn: TurnInfo
    scheduler: FleetTableStreamScheduler
    orchestrator: ComputeOrchestrator
    player_id: int
    log: list[tuple[object, ...]] = field(default_factory=list)
    root_registrations: int = 0
    consumer: threading.Thread | None = None

    @property
    def scope(self) -> FleetTableStreamScope:
        return FleetTableStreamScope(
            game_id=GAME_ID, perspective=PERSPECTIVE, turn_number=self.sample_turn.settings.turn
        )

    def script_fill(self, fill: Callable[[int, Callable[[], None]], None], monkeypatch) -> None:
        """Replace the chain fill with ``fill(call number, before_fetch)``, logging each call."""
        calls = [0]

        def prepare(*_args, before_fetch, **_kwargs) -> None:
            calls[0] += 1
            fill(calls[0], before_fetch)
            self.log.append(("fill", threading.current_thread().name))

        monkeypatch.setattr(
            "api.compute.orchestrator_submission.prepare_dependency_chain_turns", prepare
        )

    def connect(self) -> None:
        services = build_ephemeral_fleet_compute_services(
            self.sample_turn,
            persistence=memory_fleet_persistence(),
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
        )
        events = iter_fleet_table_stream_events(
            self.sample_turn,
            (self.player_id,),
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            fleet_services=services,
            persistence=services.persistence,
            scheduler=self.scheduler,
            query_context=query_context_for_fleet_services(services, host_turn=self.sample_turn),
        )

        def consume() -> None:
            for event in events:
                self.log.append(("event", event.get("type"), event.get("playerId")))

        self.consumer = threading.Thread(target=consume, name=CONSUMER_THREAD_NAME, daemon=True)
        self.consumer.start()

    def wait_for(self, entry: Callable[[tuple[object, ...]], bool]) -> None:
        deadline = time.monotonic() + LANE_FILL_WAIT_SECONDS
        while not any(entry(logged) for logged in list(self.log)):
            assert time.monotonic() < deadline, f"not logged: {self.log}"
            time.sleep(0.01)
        assert self.orchestrator.drain_background_lane(timeout=LANE_FILL_WAIT_SECONDS)

    def end(self) -> None:
        controller = controller_for_scope(self.scope)
        assert controller is not None
        end_stream_inline(self.scheduler, self.scope, controller.stream_token)
        assert self.consumer is not None
        self.consumer.join(timeout=LANE_FILL_WAIT_SECONDS)
        assert not self.consumer.is_alive()

    def fills(self) -> list[tuple[object, ...]]:
        return [entry for entry in self.log if entry[0] == "fill"]

    def first_event_index(self, event_type: str | None = None) -> int:
        return next(
            index
            for index, entry in enumerate(self.log)
            if entry[0] == "event"
            and entry[2] == self.player_id
            and (event_type is None or entry[1] == event_type)
        )


@pytest.fixture
def fleet_connect(
    sample_turn, monkeypatch, make_fleet_table_stream_scheduler
) -> Iterator[_FleetConnect]:
    reset_fleet_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = get_compute_orchestrator(worker_pool=pool)
    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_controller.resolve_player_stream_admission",
        lambda *_args, **_kwargs: SchedulePlayerAdmission(),
    )
    built = _FleetConnect(
        sample_turn=sample_turn,
        scheduler=make_fleet_table_stream_scheduler(),
        orchestrator=orchestrator,
        player_id=sample_turn.scores[0].ownerid,
    )
    real_apply = orchestrator._apply_root_registration

    def counting_apply(request, registration):
        built.root_registrations += 1
        return real_apply(request, registration)

    monkeypatch.setattr(orchestrator, "_apply_root_registration", counting_apply)
    yield built
    reset_fleet_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)


def _fill_in_place(_call: int, _before_fetch: Callable[[], None]) -> None:
    return None


def _fill_needing_a_fetch(_call: int, before_fetch: Callable[[], None]) -> None:
    before_fetch()


@pytest.mark.parametrize(
    ("fill", "fill_thread"),
    [(_fill_in_place, CONSUMER_THREAD_NAME), (_fill_needing_a_fetch, BACKGROUND_LANE_THREAD_NAME)],
    ids=["in_place", "deferred_to_the_lane"],
)
def test_connect_yields_a_rows_paint_before_its_submit_registers_it_once(
    fleet_connect, monkeypatch, fill, fill_thread
):
    fleet_connect.script_fill(fill, monkeypatch)

    fleet_connect.connect()
    fleet_connect.wait_for(lambda entry: entry[0] == "fill")
    fleet_connect.end()

    [fill_index] = [index for index, entry in enumerate(fleet_connect.log) if entry[0] == "fill"]
    assert fleet_connect.first_event_index() < fill_index
    assert fleet_connect.fills() == [("fill", fill_thread)]
    assert fleet_connect.root_registrations == 1


@pytest.mark.allows_contained_callback_errors
def test_a_connect_fill_that_fails_on_the_lane_closes_the_row_and_releases_its_run(
    fleet_connect, monkeypatch
):
    def defer_then_fail(call: int, before_fetch: Callable[[], None]) -> None:
        before_fetch()
        assert call == 2
        raise _CHAIN_FILL_ERROR

    fleet_connect.script_fill(defer_then_fail, monkeypatch)
    fleet_connect.connect()
    fleet_connect.wait_for(lambda entry: entry[:3] == ("event", "error", fleet_connect.player_id))
    [run_id] = list(fleet_connect.scheduler._runs) or [None]
    fleet_connect.end()

    assert fleet_connect.first_event_index() < fleet_connect.first_event_index("error")
    assert fleet_connect.fills() == []
    assert run_id is None
    assert fleet_connect.root_registrations == 0
