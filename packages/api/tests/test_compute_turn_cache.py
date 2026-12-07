"""Tests for the TurnInfo cache, its reader-only fill, and the orchestrator's warm walk."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.export_context import make_analytic_query_context
from api.analytics.fleet.compute_orchestration import build_fleet_materialization_leg_job_wire
from api.analytics.fleet.registration import REGISTRATION as FLEET_REGISTRATION
from api.analytics.fleet.types import (
    FleetMaterializationProvenance,
    PersistedFleetLedger,
)
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores import REGISTRATION as SCORES_REGISTRATION
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute import (
    ComputeOrchestrator,
    ComputeRequest,
    ComputeScope,
    DependencyOutputs,
    build_compute_registry,
)
from api.compute.turn_cache import TurnInfoCache
from api.models.game import TurnInfo
from api.models.turn_write import TurnWrite
from api.serialization.turn import turn_info_from_json, turn_info_to_json
from api.services.stored_turn_info_reader import turn_store_key
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    enable_backfill_earlier_turns,
    fixed_turn_settings,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.compute_orchestrator_fixtures import (
    make_compute_scope,
    make_export_scope,
)
from tests.fixtures.export_framework.harness import build_stored_turn_chain
from tests.scores_exports_helpers import scores_export_context
from tests.submission_open_helpers import explicit_submission_open

_FLEET_ANALYTIC_ID = "fleet"


@pytest.fixture(autouse=True)
def _isolate_compute_pool_singleton():
    from api.compute.pools import shutdown_compute_worker_pool_for_tests
    from api.compute.runtime import reset_orchestrators_for_tests

    shutdown_compute_worker_pool_for_tests()
    reset_orchestrators_for_tests()
    yield
    shutdown_compute_worker_pool_for_tests()
    reset_orchestrators_for_tests()


def test_turn_info_cache_fills_each_turn_once(sample_turn) -> None:
    stored_turns = build_stored_turn_chain(sample_turn, through_turn=3)
    load_calls: list[int] = []

    def counting_fill(turn_number: int):
        def fill() -> TurnInfo:
            load_calls.append(turn_number)
            return turn_info_from_json(turn_info_to_json(stored_turns[turn_number]))

        return fill

    game_id = sample_turn.game.id
    perspective = sample_turn.player.id
    cache = TurnInfoCache()
    for turn_number in (2, 2, 3, 2):
        cache.get_or_fill(game_id, perspective, turn_number, counting_fill(turn_number))

    assert load_calls == [2, 3]


def test_fleet_observation_job_wire_omits_turn(sample_turn) -> None:
    stored_turns = build_stored_turn_chain(sample_turn, through_turn=2)
    fleet_persistence = memory_fleet_persistence()
    fleet_services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=fleet_persistence,
        game_id=628580,
        perspective=1,
        stored_turns=stored_turns,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    ctx = make_analytic_query_context(
        stored_turns[2],
        TurnAnalyticsOptions(),
        load_turn=fleet_services.load_turn,
        export_services={
            _FLEET_ANALYTIC_ID: fleet_services,
            SCORES_ANALYTIC_ID: scores_export_context(
                fleet_persistence=fleet_persistence,
                turn_settings=fixed_turn_settings(sample_turn.settings),
            ),
        },
        game_id=fleet_services.game_id,
        perspective=fleet_services.perspective,
    )
    player_id = next(row.ownerid for row in sample_turn.scores)
    scope = ComputeScope(
        analytic_id=_FLEET_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=2,
        player_id=player_id,
    )

    job_wire = build_fleet_materialization_leg_job_wire(
        scope,
        dependency_outputs=DependencyOutputs(),
        ctx=ctx,
        submission_open=explicit_submission_open(),
    )

    assert "turnWire" not in job_wire
    assert job_wire["materializeTurn"] == 2


def test_observation_job_wire_does_not_embed_the_stored_prior(sample_turn) -> None:
    from api.analytics.fleet.chain import ensure_fleet_baseline_for_player

    stored_turns = build_stored_turn_chain(sample_turn, through_turn=2)
    fleet_persistence = memory_fleet_persistence()
    fleet_services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=fleet_persistence,
        game_id=628580,
        perspective=1,
        stored_turns=stored_turns,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    ctx = make_analytic_query_context(
        stored_turns[2],
        TurnAnalyticsOptions(),
        load_turn=fleet_services.load_turn,
        export_services={
            _FLEET_ANALYTIC_ID: fleet_services,
            SCORES_ANALYTIC_ID: scores_export_context(
                fleet_persistence=fleet_persistence,
                turn_settings=fixed_turn_settings(sample_turn.settings),
            ),
        },
        game_id=fleet_services.game_id,
        perspective=fleet_services.perspective,
    )
    player_id = next(row.ownerid for row in sample_turn.scores)
    prior_persisted = PersistedFleetLedger(
        ledger=ensure_fleet_baseline_for_player(628580, 1, stored_turns[1], player_id),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
    )
    fleet_services.persistence.put_ledger(
        628580,
        1,
        1,
        player_id,
        prior_persisted,
    )
    scope = ComputeScope(
        analytic_id=_FLEET_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=2,
        player_id=player_id,
    )

    job_wire = build_fleet_materialization_leg_job_wire(
        scope,
        dependency_outputs=DependencyOutputs(),
        ctx=ctx,
        submission_open=explicit_submission_open(),
    )

    assert fleet_services.persistence.get_ledger(628580, 1, 1, player_id) is not None
    assert "priorLedgerWire" not in job_wire
    assert "baselineLedgerWire" not in job_wire
    assert "provenanceWire" not in job_wire
    assert job_wire["materializeTurn"] == 2


def test_orchestrator_plan_warms_planned_turns_through_ctx_load_turn(sample_turn) -> None:
    stored_turns = build_stored_turn_chain(sample_turn, through_turn=2)
    fleet_persistence = memory_fleet_persistence()
    fleet_services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=fleet_persistence,
        game_id=628580,
        perspective=1,
        stored_turns=stored_turns,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    load_calls: list[int] = []

    def counting_load(turn_number: int):
        load_calls.append(turn_number)
        return fleet_services.load_turn(turn_number)

    ctx = make_analytic_query_context(
        stored_turns[2],
        TurnAnalyticsOptions(),
        load_turn=counting_load,
        export_services={
            _FLEET_ANALYTIC_ID: fleet_services,
            SCORES_ANALYTIC_ID: scores_export_context(
                fleet_persistence=fleet_persistence,
                turn_settings=fixed_turn_settings(sample_turn.settings),
            ),
        },
        game_id=fleet_services.game_id,
        perspective=fleet_services.perspective,
        read_backfill_earlier_turns=fleet_services.persistence.backfill_earlier_turns_enabled,
    )
    enable_backfill_earlier_turns(ctx)
    compute_registry = build_compute_registry((FLEET_REGISTRATION, SCORES_REGISTRATION))
    orchestrator = ComputeOrchestrator(compute_registry=compute_registry)
    player_id = next(row.ownerid for row in sample_turn.scores)
    scope = ComputeScope(
        analytic_id=_FLEET_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=2,
        player_id=player_id,
    )

    handle = orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    del handle

    assert {1, 2}.issubset(set(load_calls))


def _turn_load_with_cache(storage, cache: TurnInfoCache, *, on_turn_stored=None):
    from api.services.credential_service import CredentialService
    from api.services.game_service import GameService
    from api.services.stored_turn_info_reader import StoredTurnInfoReader
    from api.services.turn_load_service import TurnLoadService

    credentials = CredentialService(storage)
    games = GameService(storage, credentials)
    return TurnLoadService(
        storage,
        credentials,
        games,
        stored_turns=StoredTurnInfoReader(storage, cache),
        on_turn_stored=on_turn_stored,
    )


def test_turn_load_hits_cache_on_second_get(sample_turn) -> None:
    from unittest.mock import MagicMock

    storage = MagicMock()
    storage.get.return_value = turn_info_to_json(sample_turn)
    turns = _turn_load_with_cache(storage, TurnInfoCache())
    game_id = sample_turn.game.id
    perspective = sample_turn.player.id
    turn_number = sample_turn.settings.turn

    first = turns.get_turn_info(game_id, perspective, turn_number)
    second = turns.get_turn_info(game_id, perspective, turn_number)

    assert first is second
    storage.get.assert_called_once_with(turn_store_key(game_id, perspective, turn_number))


def test_storing_turn_document_puts_deserialized_turn(sample_turn) -> None:
    from unittest.mock import MagicMock

    cache = TurnInfoCache()
    storage = MagicMock()
    on_turn_stored = MagicMock()
    turns = _turn_load_with_cache(storage, cache, on_turn_stored=on_turn_stored)
    game_id = sample_turn.game.id
    perspective = sample_turn.player.id
    turn_number = sample_turn.settings.turn
    rst = turn_info_to_json(sample_turn)

    turns._store_turn_rst(game_id, perspective, turn_number, rst, turn=sample_turn)
    loaded = turns.get_turn_info(game_id, perspective, turn_number)

    assert loaded is sample_turn
    assert cache.underlying_load_calls == 0
    storage.get.assert_not_called()
    storage.put.assert_called_once_with(
        turn_store_key(game_id, perspective, turn_number),
        rst,
    )
    on_turn_stored.assert_called_once_with(
        TurnWrite(game_id=game_id, perspective=perspective, turn_number=turn_number)
    )


def test_storing_turn_document_replaces_stale_cached_turn(sample_turn) -> None:
    from unittest.mock import MagicMock

    cache = TurnInfoCache()
    storage = MagicMock()
    storage.get.return_value = turn_info_to_json(sample_turn)
    turns = _turn_load_with_cache(storage, cache)
    game_id = sample_turn.game.id
    perspective = sample_turn.player.id
    turn_number = sample_turn.settings.turn
    written = turn_info_from_json(turn_info_to_json(sample_turn))

    stale = turns.get_turn_info(game_id, perspective, turn_number)
    assert stale is not written
    assert cache.underlying_load_calls == 1
    assert storage.get.call_count == 1

    turns._store_turn_rst(
        game_id,
        perspective,
        turn_number,
        turn_info_to_json(written),
        turn=written,
    )
    loaded = turns.get_turn_info(game_id, perspective, turn_number)

    assert loaded is written
    assert loaded is not stale
    assert cache.underlying_load_calls == 1
    assert storage.get.call_count == 1


def test_turn_info_cache_peek_fills_nothing(sample_turn) -> None:
    cache = TurnInfoCache()

    assert cache.peek(628580, 1, 5) is None
    assert cache.underlying_load_calls == 0
    cache.put(628580, 1, 5, sample_turn)
    assert cache.peek(628580, 1, 5) is sample_turn


def test_turn_info_cache_put_replaces_cached_turn(sample_turn) -> None:
    loads: list[int] = []
    written = turn_info_from_json(turn_info_to_json(sample_turn))

    def counting_fill() -> TurnInfo:
        loads.append(5)
        return sample_turn

    cache = TurnInfoCache()
    cache.get_or_fill(628580, 1, 5, counting_fill)
    cache.put(628580, 1, 5, written)
    hit = cache.get_or_fill(628580, 1, 5, counting_fill)

    assert hit is written
    assert hit is not sample_turn
    assert loads == [5]


def test_turn_info_cache_drop_forces_reload(sample_turn) -> None:
    loads: list[int] = []

    def counting_fill() -> TurnInfo:
        loads.append(5)
        return sample_turn

    cache = TurnInfoCache()
    cache.get_or_fill(628580, 1, 5, counting_fill)
    cache.get_or_fill(628580, 1, 5, counting_fill)
    cache.drop(628580, 1, 5)
    cache.get_or_fill(628580, 1, 5, counting_fill)

    assert loads == [5, 5]


def test_turn_info_cache_drop_game_forgets_only_that_game(sample_turn) -> None:
    loads: list[tuple[int, int]] = []

    def fill_for(game_id: int, turn_number: int):
        def counting_fill() -> TurnInfo:
            loads.append((game_id, turn_number))
            return sample_turn

        return counting_fill

    cache = TurnInfoCache()
    for game_id, perspective, turn_number in ((628580, 1, 5), (628580, 2, 6), (700000, 1, 5)):
        cache.get_or_fill(game_id, perspective, turn_number, fill_for(game_id, turn_number))
    cache.drop_game(628580)
    for game_id, perspective, turn_number in ((628580, 1, 5), (628580, 2, 6), (700000, 1, 5)):
        cache.get_or_fill(game_id, perspective, turn_number, fill_for(game_id, turn_number))

    assert loads == [(628580, 5), (628580, 6), (700000, 5), (628580, 5), (628580, 6)]


def test_turn_info_cache_fill_overlapping_drop_is_not_cached(sample_turn) -> None:
    import threading

    stale = turn_info_from_json(turn_info_to_json(sample_turn))
    fill_started = threading.Event()
    drop_done = threading.Event()
    loads: list[int] = []

    def stale_fill() -> TurnInfo:
        loads.append(5)
        fill_started.set()
        assert drop_done.wait(timeout=5)
        return stale

    cache = TurnInfoCache()
    filled: list[TurnInfo] = []
    filler = threading.Thread(
        target=lambda: filled.append(cache.get_or_fill(628580, 1, 5, stale_fill))
    )
    filler.start()
    assert fill_started.wait(timeout=5)
    cache.drop(628580, 1, 5)
    drop_done.set()
    filler.join(timeout=5)

    def fresh_fill() -> TurnInfo:
        loads.append(5)
        return sample_turn

    reloaded = cache.get_or_fill(628580, 1, 5, fresh_fill)

    assert filled == [stale]
    assert reloaded is sample_turn
    assert loads == [5, 5]


def test_the_warm_walk_does_not_install_a_held_turn_after_its_drop(sample_turn) -> None:
    from api.compute.dag import PlannedComputeNode
    from api.compute.orchestrator_submission import warm_planned_scope_turns
    from api.services.stored_turn_info_reader import StoredTurnInfoReader
    from api.storage.memory_asset import MemoryAssetBackend

    export_scope = make_export_scope(sample_turn)
    game_id, perspective, turn_number = (
        export_scope.game_id,
        export_scope.perspective,
        export_scope.turn,
    )
    storage = MemoryAssetBackend(initial={})
    storage.put(turn_store_key(game_id, perspective, turn_number), turn_info_to_json(sample_turn))
    cache = TurnInfoCache()
    reader = StoredTurnInfoReader(storage, cache)
    held = reader.get_turn_info(game_id, perspective, turn_number)
    cache.drop(game_id, perspective, turn_number)
    loaded_turns: list[int] = []

    def load_held_turn(stored_turn_number: int) -> TurnInfo | None:
        loaded_turns.append(stored_turn_number)
        return held if stored_turn_number == turn_number else None

    ctx = make_analytic_query_context(
        held,
        TurnAnalyticsOptions(),
        load_turn=load_held_turn,
        game_id=game_id,
        perspective=perspective,
    )
    prior_export_scope = replace(export_scope, turn=turn_number - 1)
    prior_scope = make_compute_scope("held-turn", prior_export_scope)
    planned = (
        PlannedComputeNode(
            scope=make_compute_scope("held-turn", export_scope),
            export_scope=export_scope,
            dependency_scopes=(prior_scope,),
        ),
        PlannedComputeNode(
            scope=prior_scope, export_scope=prior_export_scope, dependency_scopes=()
        ),
    )

    warm_planned_scope_turns(ctx, planned)

    assert loaded_turns == [turn_number - 1, turn_number]
    assert cache.peek(game_id, perspective, turn_number) is None
    assert reader.get_turn_info(game_id, perspective, turn_number) is not held
