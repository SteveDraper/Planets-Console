"""Load paths and analytics around a superseded pre-host turn N.

A closed accelerated game hides a stored pre-host turn N from turn-content reads
but not from settings reads. The pre-N cascade still reads settings at N, a chain
fill refetches N through ensure, and an open game's visible pre-host N (no
scoreboard row N) degrades cleanly in scores and fleet.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import fields, replace

import pytest
from api.analytics.export_turn_fill import prepare_dependency_chain_turns
from api.analytics.export_types import ExportScope
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.military_score_inference.inference_api_payload import STATUS_NO_PRIOR_TURN
from api.callback_containment import FailureCollector
from api.errors import NotFoundError
from api.models.game import TurnInfo
from api.models.player import Score
from api.models.turn_write import TurnWrite
from api.serialization.backfill_earlier_turns import (
    backfill_earlier_turns_document,
    backfill_earlier_turns_store_key,
)
from api.serialization.turn import turn_info_to_json
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.stored_turn_info_reader import StoredTurnInfoReader, turn_store_key
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.game_info_test_helpers import (
    accelerated_game_info_json,
    accelerated_turn_json,
    load_turn_sample_json,
)

from tests.fleet_fixtures import final_fleet_ledger
from tests.production_dag_harness import WAIT_SECONDS, ProductionDag, build_production_dag
from tests.scores_exports_helpers import cached_inference_row, inference_target_player_id
from tests.turn_stored_harness_helpers import (
    GAME_ID,
    PERSPECTIVE,
    TurnSource,
    build_stored_game,
)

PLAYER_ID = 8


_SCORE_IDENTITY_FIELDS = frozenset({"id", "dateadded", "ownerid", "accountid"})


def _turn_one_row(score: Score) -> Score:
    """``score`` as its owner's zeroed turn-1 scoreboard row."""
    return replace(
        score,
        turn=1,
        **{
            score_field.name: 0
            for score_field in fields(score)
            if score_field.name not in _SCORE_IDENTITY_FIELDS | {"turn"}
            and isinstance(getattr(score, score_field.name), int)
        },
    )


def _pre_host(turn: TurnInfo) -> TurnInfo:
    """``turn`` as stored before the first full host: host turn 1, only turn-1 score rows."""
    return replace(
        turn,
        game=replace(turn.game, turn=1),
        scores=[_turn_one_row(score) for score in turn.scores],
    )


@pytest.mark.usefixtures("no_live_streams")
def test_writing_n_plus_1_over_a_superseded_n_and_row_n_deletes_the_backfill_ledgers() -> None:
    accelerated_turns = 5
    storage = MemoryAssetBackend(initial={})
    storage.put(
        f"games/{GAME_ID}/info",
        accelerated_game_info_json(
            accelerated_turns=accelerated_turns, game_turn=7, player_turns=(5, 5)
        ),
    )
    storage.put(
        turn_store_key(GAME_ID, PERSPECTIVE, accelerated_turns),
        accelerated_turn_json(
            load_turn_sample_json(),
            turn_number=accelerated_turns,
            game_turn=1,
            accelerated_turns=accelerated_turns,
        ),
    )
    reader = StoredTurnInfoReader(storage)
    rows = InferenceRowPersistenceService(storage)
    fleet = FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))
    invalidation = InferenceInvalidationService(
        rows, stored_turn_facts=reader, fleet_persistence=fleet
    )
    rows.put_row_without_notify(
        GAME_ID, PERSPECTIVE, accelerated_turns, PLAYER_ID, cached_inference_row()
    )
    backfill_turns = range(2, accelerated_turns)
    for turn_number in backfill_turns:
        fleet.put_ledger(
            GAME_ID, PERSPECTIVE, turn_number, PLAYER_ID, final_fleet_ledger(PLAYER_ID)
        )
    with pytest.raises(NotFoundError):
        reader.get_turn_info(GAME_ID, PERSPECTIVE, accelerated_turns)

    write = TurnWrite(GAME_ID, PERSPECTIVE, accelerated_turns + 1)
    failures = FailureCollector()
    invalidation.invalidate_for_turn_write(invalidation.plan_turn_write(write), failures)

    assert failures.first_error is None

    assert not any(
        fleet.has_ledger(GAME_ID, PERSPECTIVE, turn_number, PLAYER_ID)
        for turn_number in backfill_turns
    )


@pytest.fixture
def _isolated_compute() -> Iterator[None]:
    from api.compute.pools import shutdown_compute_worker_pool_for_tests
    from api.compute.runtime import reset_orchestrators_for_tests

    shutdown_compute_worker_pool_for_tests()
    reset_orchestrators_for_tests()
    yield
    shutdown_compute_worker_pool_for_tests()
    reset_orchestrators_for_tests()


@pytest.mark.usefixtures("_isolated_compute")
def test_chain_fill_on_a_hidden_n_refetches_it_through_ensure(sample_turn, monkeypatch) -> None:
    # The stored sample info is closed with N = 3.
    accelerated_turns = 3
    game = build_stored_game(
        TurnSource(sample_turn, accelerated_turns=accelerated_turns), monkeypatch
    )
    game.store_turns([1, 2, accelerated_turns + 1])
    game.storage.put(
        turn_store_key(GAME_ID, PERSPECTIVE, accelerated_turns),
        turn_info_to_json(_pre_host(game.turns.turn_at(accelerated_turns))),
    )
    game.storage.put(
        backfill_earlier_turns_store_key(GAME_ID), backfill_earlier_turns_document(True)
    )
    game.drop_cached_turns()
    scope_turn = accelerated_turns + 1
    ctx = game.query_context(scope_turn)

    prepare_dependency_chain_turns(
        ctx,
        "fleet",
        ExportScope(
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            turn=scope_turn,
            player_id=inference_target_player_id(game.turns.turn_at(scope_turn)),
        ),
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
        before_fetch=lambda: None,
    )

    assert game.planets.fetched_turns() == [accelerated_turns]
    refetched = game.stack.turns.get_turn_info(GAME_ID, PERSPECTIVE, accelerated_turns)
    assert refetched.game.turn == accelerated_turns


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


@pytest.mark.usefixtures("no_scores_row_runs")
def test_scores_and_fleet_at_a_visible_pre_host_n_complete(dag) -> None:
    accelerated_turns = dag.game.turns.accelerated_turns
    dag.game.storage.put(
        f"games/{GAME_ID}/info",
        accelerated_game_info_json(
            accelerated_turns=accelerated_turns,
            game_turn=1,
            player_turns=(accelerated_turns,) * 3,
        ),
    )
    dag.game.storage.put(
        turn_store_key(GAME_ID, PERSPECTIVE, accelerated_turns),
        turn_info_to_json(_pre_host(dag.game.turns.turn_at(accelerated_turns))),
    )
    dag.game.drop_cached_turns()
    assert (
        dag.game.stack.turns.get_turn_info(GAME_ID, PERSPECTIVE, accelerated_turns).game.turn == 1
    )
    assert not dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, accelerated_turns, dag.player_id)
    outcome: dict[str, object] = {}

    def ensure() -> None:
        outcome["handles"] = dag.orchestrator.ensure_scopes(
            (dag.request("fleet", accelerated_turns), dag.request("scores", accelerated_turns)),
            timeout=WAIT_SECONDS,
        )

    ensurer = threading.Thread(target=ensure, name="ensure", daemon=True)
    ensurer.start()
    dag.run_until(ensurer)

    handles = outcome["handles"]
    assert [(handle.state, handle.error) for handle in handles] == [
        ("complete", None),
        ("complete", None),
    ]
    assert dag.game.planets.fetched_turns() == []
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, accelerated_turns, dag.player_id)
    ledger = dag.fleet.get_ledger(GAME_ID, PERSPECTIVE, accelerated_turns, dag.player_id)
    assert ledger is not None and ledger.ledger.records == []
    row = InferenceRowPersistenceService(dag.game.storage).get_row(
        GAME_ID, PERSPECTIVE, accelerated_turns, dag.player_id
    )
    assert row is not None and row.is_complete
    assert row.status == STATUS_NO_PRIOR_TURN
