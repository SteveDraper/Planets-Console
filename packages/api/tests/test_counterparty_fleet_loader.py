"""The counterparty fleet loader: which donor ledgers it accepts, and which rows get one."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.constants import ANALYTIC_ID, FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.counterparty_ledger import counterparty_fleet_loader
from api.analytics.fleet.injected_services import FleetComputeServices
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.types import (
    CounterpartyFleet,
    CounterpartyFleetLoader,
    FleetMaterializationProvenance,
    FleetRetiredTraded,
    FleetShipRecord,
    PersistedFleetLedger,
)
from api.analytics.military_score_inference import analytic, inference_row_runner, policy_ladder
from api.analytics.military_score_inference.actions import ActionCatalog, build_inference_problem
from api.analytics.military_score_inference.inference_row_runner import (
    InferenceTierJobCallbacks,
    TierJobContinue,
    run_inference_tier_job,
)
from api.analytics.military_score_inference.tier_ladder import LadderRebuild, rebuild_tier_ladder
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.models.game import GameSettings
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import PROCESS_SCOPE_NODE_VIEWS
from api_test_support.fleet_compute_services_helpers import fleet_compute_services_over_turns

from tests.accelerated_segment_helpers import ACCELERATED_ROWS
from tests.fleet_fixtures import final_fleet_ledger, retire_ledger_record
from tests.scores_exports_helpers import inference_target_player_id
from tests.scores_ladder_helpers import ladder_session

GAME_ID = 7
PERSPECTIVE = 3
TURN_NUMBER = 4
PRIOR_TURN = TURN_NUMBER - 1
PLAYER_ID = 11

MISSING = CounterpartyFleet(status="missing", active_records=())
NOT_FINAL = CounterpartyFleet(status="not_final", active_records=())


@pytest.fixture
def backend() -> MemoryAssetBackend:
    return MemoryAssetBackend(initial={})


@pytest.fixture
def fleet_persistence(backend) -> FleetSnapshotPersistenceService:
    return FleetSnapshotPersistenceService(backend)


@pytest.fixture
def settings(sample_turn) -> GameSettings:
    """Settings of a game without an accelerated start."""
    return replace(sample_turn.settings, turn=TURN_NUMBER, acceleratedturns=0)


def _query_context(services: FleetComputeServices | None) -> AnalyticQueryContext:
    export_services: dict[str, object] = {}
    if services is not None:
        export_services[ANALYTIC_ID] = services
    return AnalyticQueryContext(
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        ambient_turn=TURN_NUMBER,
        options=TurnAnalyticsOptions(),
        load_turn=lambda _turn: None,
        export_registry={},
        export_services=export_services,
    )


def _services(persistence: FleetSnapshotPersistenceService) -> FleetComputeServices:
    return fleet_compute_services_over_turns(
        persistence=persistence,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        load_turn=lambda _turn: None,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )


def _loader(
    query_context: AnalyticQueryContext | None,
    settings: GameSettings,
    *,
    turn_number: int = TURN_NUMBER,
) -> CounterpartyFleetLoader | None:
    return counterparty_fleet_loader(
        query_context,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        settings=settings,
        turn_number=turn_number,
    )


def _put_prior_ledger(
    persistence: FleetSnapshotPersistenceService, persisted: PersistedFleetLedger
) -> None:
    persistence.put_ledger(GAME_ID, PERSPECTIVE, PRIOR_TURN, PLAYER_ID, persisted)


def _final_ledger_with_a_ship() -> PersistedFleetLedger:
    persisted = final_fleet_ledger(PLAYER_ID)
    persisted.ledger.records.append(FleetShipRecord(record_id="active-ship"))
    return persisted


def _epochs(persistence: FleetSnapshotPersistenceService) -> tuple[int, int]:
    return (
        persistence.player_invalidation_generation(GAME_ID, PERSPECTIVE, PLAYER_ID),
        persistence.turn_invalidation_generation(GAME_ID, PERSPECTIVE, PLAYER_ID, PRIOR_TURN),
    )


# --- When there is a loader ---


def test_loader_is_absent_without_context_or_services(fleet_persistence, settings) -> None:
    assert _loader(None, settings) is None
    assert _loader(_query_context(None), settings) is None
    assert _loader(_query_context(_services(fleet_persistence)), settings) is not None


@pytest.mark.parametrize(
    ("accelerated_turns", "turn_number", "has_loader"),
    [
        pytest.param(0, 1, False, id="opening-turn"),
        pytest.param(0, 2, True, id="second-turn"),
        pytest.param(3, 3, False, id="first-reliable-turn"),
        pytest.param(3, 4, True, id="after-first-reliable-turn"),
    ],
)
def test_a_turn_that_starts_its_chain_has_no_loader(
    fleet_persistence, settings, accelerated_turns, turn_number, has_loader
) -> None:
    load = _loader(
        _query_context(_services(fleet_persistence)),
        replace(settings, acceleratedturns=accelerated_turns),
        turn_number=turn_number,
    )
    assert (load is not None) is has_loader


# --- What a load returns ---


def test_a_player_without_a_stored_ledger_is_missing(fleet_persistence, settings) -> None:
    load = _loader(_query_context(_services(fleet_persistence)), settings)
    assert load(PLAYER_ID) == MISSING


def test_a_final_ledger_gives_its_active_records_only(fleet_persistence, settings) -> None:
    persisted = _final_ledger_with_a_ship()
    persisted.ledger.records += [
        FleetShipRecord(record_id="lost-ship"),
        FleetShipRecord(record_id="traded-ship"),
    ]
    retire_ledger_record(persisted.ledger, "lost-ship")
    retire_ledger_record(
        persisted.ledger, "traded-ship", FleetRetiredTraded(counterparty_player_id=2)
    )
    load = _loader(_query_context(_services(fleet_persistence)), settings)
    _put_prior_ledger(fleet_persistence, persisted)

    fleet = load(PLAYER_ID)

    assert fleet.status == "final"
    assert [record.record_id for record in fleet.active_records] == ["active-ship"]


def test_a_final_ledger_without_ships_is_still_final(fleet_persistence, settings) -> None:
    _put_prior_ledger(fleet_persistence, final_fleet_ledger(PLAYER_ID))
    load = _loader(_query_context(_services(fleet_persistence)), settings)
    assert load(PLAYER_ID) == CounterpartyFleet(status="final", active_records=())


def test_a_ledger_with_an_evidence_gap_is_not_final(fleet_persistence, settings) -> None:
    _put_prior_ledger(
        fleet_persistence,
        replace(_final_ledger_with_a_ship(), provenance=FleetMaterializationProvenance()),
    )
    load = _loader(_query_context(_services(fleet_persistence)), settings)
    assert load(PLAYER_ID) == NOT_FINAL


def test_loading_a_stale_version_ledger_deletes_no_file_and_moves_no_epoch(
    backend, fleet_persistence, settings
) -> None:
    _put_prior_ledger(fleet_persistence, _final_ledger_with_a_ship())
    key = fleet_persistence.ledger_key(GAME_ID, PERSPECTIVE, PRIOR_TURN, PLAYER_ID)
    stale_document = {
        **backend.get(key),
        "materializationVersion": FLEET_MATERIALIZATION_VERSION - 1,
    }
    backend.put(key, stale_document)
    epochs = _epochs(fleet_persistence)
    load = _loader(_query_context(_services(fleet_persistence)), settings)

    assert load(PLAYER_ID) == NOT_FINAL

    assert backend.get(key) == stale_document
    assert _epochs(fleet_persistence) == epochs


# --- Which rows get a loader ---


@pytest.fixture
def ladder_loaders(monkeypatch) -> list[CounterpartyFleetLoader | None]:
    """The loader each ladder solved with, one per ladder, on the stream and in batch."""
    loaders: list[CounterpartyFleetLoader | None] = []

    def finish_ladder(state, observation, _turn, **_kwargs) -> None:
        loaders.append(state.load_counterparty_fleet)
        state.catalog = ActionCatalog((), (), {})
        state.problem = build_inference_problem(observation, state.catalog)
        state.ladder_complete = True

    for solving_module in (inference_row_runner, policy_ladder):
        monkeypatch.setattr(solving_module, "run_policy_ladder_tier_step", finish_ladder)
    return loaders


@pytest.fixture
def row_session(sample_turn, fleet_persistence):
    session = ladder_session(sample_turn, inference_target_player_id(sample_turn))
    session.query_context = _query_context(_services(fleet_persistence))
    return session


def _solve_on_the_stream(session, orchestration) -> None:
    run = new_tier_row_run(session, orchestration=orchestration)
    run.ladder = rebuild_tier_ladder(
        session, run.ladder, LadderRebuild(user_override=None, scores_epoch=0)
    )
    callbacks = InferenceTierJobCallbacks(
        emit_tier_started_progress=lambda: None,
        emit_progress=lambda: None,
        emit_held_solutions=lambda: None,
    )
    while isinstance(run_inference_tier_job(run, callbacks), TierJobContinue):
        pass


def _row_score(session):
    return next(row for row in session.turn.scores if row.ownerid == session.player_id)


def test_an_ordinary_stream_row_solves_with_a_loader(row_session, ladder_loaders) -> None:
    _solve_on_the_stream(row_session, None)

    [load] = ladder_loaders
    assert load is not None
    assert load(PLAYER_ID) == MISSING


@pytest.mark.parametrize("build_orchestration", ACCELERATED_ROWS)
def test_accelerated_segments_on_the_stream_solve_without_a_loader(
    row_session, ladder_loaders, build_orchestration
) -> None:
    orchestration = build_orchestration(row_session.turn, _row_score(row_session))

    _solve_on_the_stream(row_session, orchestration)

    assert ladder_loaders == [None] * len(orchestration.segments)


@pytest.mark.parametrize("build_orchestration", ACCELERATED_ROWS)
def test_accelerated_segments_in_batch_solve_without_a_loader(
    row_session, ladder_loaders, build_orchestration, monkeypatch
) -> None:
    score = _row_score(row_session)
    path = build_orchestration(row_session.turn, score).path
    monkeypatch.setattr(analytic, "resolve_inference_path", lambda *_args, **_kwargs: path)

    analytic.run_inference_with_artifacts(
        score, row_session.turn, load_counterparty_fleet=lambda _player_id: MISSING
    )

    assert ladder_loaders == [None] * len(path.segments)
