"""Later-file refresh: target re-checks after the rebuild, and where the refresh stops."""

from __future__ import annotations

import threading

import pytest
from api.analytics.fleet.approximate_fleet import (
    pending_on_walk_hop_predicate,
    refresh_following_approximate_fleets,
)
from api.analytics.fleet.chain import get_or_materialize_fleet_ledger_for_player
from api.analytics.fleet.compute_scope import fleet_compute_scope
from api.analytics.fleet.serialization import persisted_fleet_ledger_to_json
from api.compute.scope import ComputeScope
from api.compute.scope_node_view import ScopeNodeView, ScopeNodeViews
from api.compute.submission_open import SubmissionOpen
from api_test_support.export_chain_test_fixtures import PROCESS_SCOPE_NODE_VIEWS
from api_test_support.fleet_compute_services_helpers import fleet_turn_reads_over

from tests.fleet_fixtures import refuse_whole_ledger_reads
from tests.test_approximate_fleet import (
    _bind,
    _known_ship_ids,
    _prior,
    _put,
    _record,
    _stored,
    _turn,
)


def _never_pending_on_walk_hop(_turn: int) -> bool:
    return False


def test_later_refresh_skips_put_when_ensure_final_lands_during_rebuild(monkeypatch) -> None:
    import api.analytics.fleet.approximate_fleet as approximate_fleet

    turn4 = _turn(turn_number=4, ship_ids=(8,), capitalships=3, freighters=0)
    turn5 = _turn(turn_number=5, ship_ids=(21,), capitalships=3, freighters=0)
    turn6 = _turn(turn_number=6, ship_ids=(30,), capitalships=3, freighters=0)
    services, _ctx, player_id = _bind(turn5, turn4, turn6)
    _put(services, player_id, 4, _prior(player_id, [_record("kept-ship", ship_id=11)], final=True))
    _put(services, player_id, 6, _prior(player_id, [_record("stale-ship", ship_id=99)]))
    generation = services.persistence.player_invalidation_generation(
        services.game_id,
        services.perspective,
        player_id,
    )
    sealed: dict[str, object] = {}
    real_after_prior = approximate_fleet.fleet_ledger_after_prior

    def store_ensure_final_during_rebuild(*args, **kwargs):
        before_put = services.persistence.player_invalidation_generation(
            services.game_id,
            services.perspective,
            player_id,
        )
        _put(
            services,
            player_id,
            6,
            _prior(player_id, [_record("closed-ship", ship_id=77)], final=True),
        )
        after_put = services.persistence.player_invalidation_generation(
            services.game_id,
            services.perspective,
            player_id,
        )
        assert before_put == after_put == generation
        sealed["ledger"] = persisted_fleet_ledger_to_json(_stored(services, player_id, 6))
        return real_after_prior(*args, **kwargs)

    monkeypatch.setattr(
        approximate_fleet,
        "fleet_ledger_after_prior",
        store_ensure_final_during_rebuild,
    )

    saved = get_or_materialize_fleet_ledger_for_player(
        services.persistence,
        services.game_id,
        services.perspective,
        player_id,
        turn5,
        turns=services,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )

    stored = _stored(services, player_id, 6)
    assert 21 in _known_ship_ids(saved)
    assert sealed["ledger"] == persisted_fleet_ledger_to_json(stored)
    assert services.persistence.ledger_is_ensure_final(
        services.game_id,
        services.perspective,
        6,
        player_id,
        stored,
    )
    assert (
        services.persistence.player_invalidation_generation(
            services.game_id,
            services.perspective,
            player_id,
        )
        == generation
    )


def test_refresh_does_no_work_when_saved_turn_meets_the_stop() -> None:
    """A saved turn at or past the ceiling reads nothing and writes nothing."""

    class _CountingPersistence:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def player_invalidation_generation(self, *_args: object, **_kwargs: object) -> int:
            self.calls.append("generation")
            return 0

        def get_ledger_metadata(self, *_args: object, **_kwargs: object) -> None:
            self.calls.append("get_ledger_metadata")
            return None

        def ledger_is_ensure_final(self, *_args: object, **_kwargs: object) -> bool:
            self.calls.append("ensure_final")
            return False

        def put_ledger(self, *_args: object, **_kwargs: object) -> None:
            self.calls.append("put_ledger")
            return None

    def assert_no_work(saved_turn: int, stop_after_turn: int) -> None:
        persistence = _CountingPersistence()

        def load_turn(turn_number: int) -> None:
            persistence.calls.append(f"load:{turn_number}")
            return None

        refresh_following_approximate_fleets(
            persistence=persistence,  # type: ignore[arg-type]
            game_id=1,
            perspective=1,
            player_id=1,
            saved_turn=saved_turn,
            player_invalidation_generation=0,
            turns=fleet_turn_reads_over(load_turn),
            inference_materialization=None,
            stop_after_turn=stop_after_turn,
            is_pending_on_walk_hop=_never_pending_on_walk_hop,
        )
        assert persistence.calls == []

    assert_no_work(5, 5)
    assert_no_work(6, 5)


def test_refresh_stops_at_an_ensure_final_target_without_loading_its_ledger(monkeypatch) -> None:
    services, player_id, _turn5 = _bind_with_stale_later_files()
    _put(
        services, player_id, 5, _prior(player_id, [_record("closed-ship", ship_id=77)], final=True)
    )
    refuse_whole_ledger_reads(monkeypatch)

    refresh_following_approximate_fleets(
        persistence=services.persistence,
        game_id=services.game_id,
        perspective=services.perspective,
        player_id=player_id,
        saved_turn=4,
        player_invalidation_generation=services.persistence.player_invalidation_generation(
            services.game_id,
            services.perspective,
            player_id,
        ),
        turns=services,
        inference_materialization=None,
        stop_after_turn=None,
        is_pending_on_walk_hop=_never_pending_on_walk_hop,
    )


class _NodeViews(ScopeNodeViews):
    """Orchestrator nodes a test names, one view per scope."""

    def __init__(self, views: dict[ComputeScope, ScopeNodeView]) -> None:
        self._views = views

    def peek_scope_view(self, scope: ComputeScope) -> ScopeNodeView | None:
        return self._views.get(scope)


def _running_fleet_node(services, player_id: int, turn_number: int, *, on_walk: bool):
    scope = fleet_compute_scope(
        game_id=services.game_id,
        perspective=services.perspective,
        turn=turn_number,
        player_id=player_id,
    )
    view = ScopeNodeView(
        state="running",
        step_index=0,
        dependency_scopes=frozenset(),
        result_wire=None,
        submission_open=SubmissionOpen(on_walk=on_walk),
    )
    return {scope: view}


def _bind_with_stale_later_files(*later_turn_numbers: int):
    """Final prior at 4, a turn to save at 5, and a stale approximate file at each later turn."""
    turn4 = _turn(turn_number=4, ship_ids=(8,), capitalships=3, freighters=0)
    turn5 = _turn(turn_number=5, ship_ids=(21,), capitalships=3, freighters=0)
    later_turns = [
        _turn(turn_number=number, ship_ids=(30 + number,), capitalships=3, freighters=0)
        for number in later_turn_numbers
    ]
    services, _ctx, player_id = _bind(turn5, turn4, *later_turns)
    _put(services, player_id, 4, _prior(player_id, [_record("kept-ship", ship_id=11)], final=True))
    for number in later_turn_numbers:
        _put(services, player_id, number, _prior(player_id, [_record("stale-ship", ship_id=99)]))
    return services, player_id, turn5


def _refreshed_turns(services, player_id: int, turn_numbers: tuple[int, ...]) -> set[int]:
    """Later turns whose stale file has been replaced from the kept prior."""
    refreshed: set[int] = set()
    for number in turn_numbers:
        record_ids = {
            record.record_id for record in _stored(services, player_id, number).ledger.records
        }
        if "stale-ship" not in record_ids:
            assert "kept-ship" in record_ids, number
            refreshed.add(number)
    return refreshed


def test_living_save_with_no_walk_replaces_every_later_approximate_file() -> None:
    later_turns = (6, 7, 8)
    services, player_id, turn5 = _bind_with_stale_later_files(*later_turns)

    get_or_materialize_fleet_ledger_for_player(
        services.persistence,
        services.game_id,
        services.perspective,
        player_id,
        turn5,
        turns=services,
        scope_views=_NodeViews({}),
    )

    assert _refreshed_turns(services, player_id, later_turns) == set(later_turns)


@pytest.mark.parametrize(
    ("node_at_seven_is_on_walk", "refreshed"),
    [(True, {6}), (False, {6, 7, 8})],
    ids=["on-walk-hop-stops", "off-walk-node-does-not-stop"],
)
def test_refresh_stops_at_the_first_pending_on_walk_hop(
    node_at_seven_is_on_walk: bool, refreshed: set[int]
) -> None:
    """A pending on-walk hop at 7 leaves 7 and 8 to that hop; a pending off-walk node does not."""
    later_turns = (6, 7, 8)
    services, player_id, _turn5 = _bind_with_stale_later_files(*later_turns)
    _put(services, player_id, 5, _prior(player_id, [_record("kept-ship", ship_id=11)]))
    scope_views = _NodeViews(
        _running_fleet_node(services, player_id, 7, on_walk=node_at_seven_is_on_walk)
    )

    refresh_following_approximate_fleets(
        persistence=services.persistence,
        game_id=services.game_id,
        perspective=services.perspective,
        player_id=player_id,
        saved_turn=5,
        player_invalidation_generation=services.persistence.player_invalidation_generation(
            services.game_id,
            services.perspective,
            player_id,
        ),
        turns=services,
        inference_materialization=None,
        stop_after_turn=None,
        is_pending_on_walk_hop=pending_on_walk_hop_predicate(
            scope_views,
            game_id=services.game_id,
            perspective=services.perspective,
            player_id=player_id,
        ),
    )

    assert _refreshed_turns(services, player_id, later_turns) == refreshed


def test_refresh_put_does_not_replace_an_ensure_final_ledger_stored_after_its_check(
    monkeypatch,
) -> None:
    """A final ledger stored between the target check and the put stays; the walk stops."""
    later_turns = (6, 7)
    services, player_id, _turn5 = _bind_with_stale_later_files(*later_turns)
    _put(services, player_id, 5, _prior(player_id, [_record("kept-ship", ship_id=11)]))
    persistence = services.persistence
    real_put_ledger = persistence.put_ledger
    walk_reached_put = threading.Event()
    final_stored = threading.Event()

    def put_after_off_walk_final(*args, **kwargs):
        walk_reached_put.set()
        assert final_stored.wait(timeout=5)
        return real_put_ledger(*args, **kwargs)

    def off_walk_final_persist() -> None:
        assert walk_reached_put.wait(timeout=5)
        real_put_ledger(
            services.game_id,
            services.perspective,
            6,
            player_id,
            _prior(player_id, [_record("closed-ship", ship_id=77)], final=True),
        )
        final_stored.set()

    monkeypatch.setattr(persistence, "put_ledger", put_after_off_walk_final)
    off_walk_node = threading.Thread(target=off_walk_final_persist)
    off_walk_node.start()

    refresh_following_approximate_fleets(
        persistence=persistence,
        game_id=services.game_id,
        perspective=services.perspective,
        player_id=player_id,
        saved_turn=5,
        player_invalidation_generation=persistence.player_invalidation_generation(
            services.game_id,
            services.perspective,
            player_id,
        ),
        turns=services,
        inference_materialization=None,
        stop_after_turn=None,
        is_pending_on_walk_hop=_never_pending_on_walk_hop,
    )
    off_walk_node.join(timeout=5)

    stored = _stored(services, player_id, 6)
    assert {record.record_id for record in stored.ledger.records} == {"closed-ship"}
    assert persistence.ledger_is_ensure_final(
        services.game_id,
        services.perspective,
        6,
        player_id,
        stored,
    )
    assert _refreshed_turns(services, player_id, (7,)) == set()
