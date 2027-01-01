"""What the user sees when Core raises: no perspective or player number, and one log line.

Each listed error is triggered with perspective 97 and player 83, distinctive
numbers its internal message holds and its client text must not.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from api.analytics.export_dependency_walk import walk_dependency_tree
from api.analytics.export_types import ExportScope
from api.analytics.fleet import chain
from api.analytics.fleet.ledger_invariants import validate_fleet_ledger
from api.analytics.fleet.off_mode_persist import refuse_stale_fleet_epoch
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.stored_documents import read_json_object
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetLedgerWriteIntent,
    FleetMaterializationProvenance,
    FleetShipRecord,
    PersistedFleetLedger,
)
from api.analytics.homeworld_locator.baseline_ensure import _durable_viewpoint_perspective
from api.analytics.military_score_inference.inference_path import NoPriorTurnPath
from api.analytics.military_score_inference.inference_stream_domain_events import RowFailed
from api.analytics.military_score_inference.inference_stream_rows import build_inference_row_plan
from api.analytics.scores import exports as scores_exports
from api.analytics.scores.epoch import ScoresEpochPersistGuard
from api.analytics.visibility.compute_orchestration import (
    VISIBILITY_PERSISTENCE_POLICY,
    build_visibility_coverage_job,
)
from api.analytics.visibility.persistence import (
    VisibilityCoverageMissingError,
    VisibilityPersistenceService,
)
from api.analytics.visibility.types import SINGLE_TURN_COVERAGE, TurnCoverage
from api.compute.errors import ComputeRequesterEndedError, PersistDependencyRecoveryExhaustedError
from api.compute.orchestrator_observers import ScopeLifecycleSnapshot
from api.compute.scope import ComputeScope
from api.compute.step_execution_key import ExecutionRef
from api.concepts.accelerated_scoreboard_split import first_reliable_row_deltas
from api.errors import make_http_exception_handler
from api.exceptions import (
    INTERNAL_ERROR_DETAIL,
    ConflictError,
    CoreAPIError,
    DiscardedWorkRefused,
    FleetScoresEvidenceOpenError,
    InferenceSearchInvariantError,
    NotFoundError,
    PlanetsConsoleError,
    ValidationError,
    client_error_detail,
    log_withheld_error,
)
from api.models.game import TurnInfo
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL
from api.models.turn_write import TurnWrite
from api.services.game_service import GameService
from api.services.homeworld_assertion_service import HomeworldAssertionService
from api.services.load_all_archive import parse_load_all_zip
from api.services.player_scores_row_sweep import RowsSuperseded, RowsSupersededPartially
from api.services.stored_turn_info_reader import StoredTurnInfoReader
from api.services.territory_movie import TerritoryMovieService
from api.services.turn_load_service import TurnLoadService
from api.services.turn_stored_fan_out import TurnStoredInvalidationError
from api.storage.memory_asset import MemoryAssetBackend
from api.streaming.table_stream.connect import AdmissionAttempt, AdmissionDispatch, AdmissionSubmit
from api.transport.fleet_table_stream import stream_fleet_table_ndjson
from api.transport.inference_stream import stream_inference_ndjson
from api.transport.load_all_turns import stream_load_all_turns
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import fleet_turn_reads_over

from tests.file_storage_helpers import open_file_storage_backend
from tests.table_stream_recording_controller import RecordingController

GAME_ID = 1
PERSPECTIVE = 97
PLAYER_ID = 83
TURN = 5
SLOT_NUMBERS = (str(PERSPECTIVE), str(PLAYER_ID))
TURN_KEY = f"games/{GAME_ID}/{PERSPECTIVE}/turns/{TURN}"
LEDGER_KEY = f"{TURN_KEY}/analytics/fleet/{PLAYER_ID}"
SCORES_SCOPE = ComputeScope("scores", GAME_ID, PERSPECTIVE, TURN, PLAYER_ID)
FLEET_SCOPE = replace(SCORES_SCOPE, analytic_id="fleet")
EXPORT_SCOPE = ExportScope(game_id=GAME_ID, perspective=PERSPECTIVE, turn=TURN, player_id=PLAYER_ID)
FALLBACK = "the fallback"


@dataclass(frozen=True)
class Case:
    """What a trigger may use to raise its error."""

    sample_turn: TurnInfo
    tmp_path: Path
    monkeypatch: pytest.MonkeyPatch

    def turn(self, turn_number: int = TURN) -> TurnInfo:
        """The sample turn, renumbered; its roster holds neither slot number."""
        settings = replace(self.sample_turn.settings, turn=turn_number)
        return replace(self.sample_turn, settings=settings)

    def turn_with_player(self, turn_number: int = TURN) -> TurnInfo:
        turn = self.turn(turn_number)
        return replace(turn, player=replace(turn.player, id=PLAYER_ID))


Trigger = Callable[[Case], object]


def _reader(storage: object) -> StoredTurnInfoReader:
    return StoredTurnInfoReader(storage)  # type: ignore[arg-type]


def _stored_turn_not_found(case: Case) -> object:
    return _reader(MemoryAssetBackend()).get_turn_info(GAME_ID, PERSPECTIVE, TURN)


def _superseded_turn(case: Case) -> object:
    reader = _reader(MemoryAssetBackend())
    case.monkeypatch.setattr(reader, "_load_turn_info_from_storage", lambda *_: case.turn())
    case.monkeypatch.setattr(reader, "is_superseded_document", lambda *_: True)
    return reader.get_turn_info(GAME_ID, PERSPECTIVE, TURN)


def _no_prior_chain_turn(case: Case) -> object:
    settings = case.turn(1).settings
    return _reader(MemoryAssetBackend())._load_raw_prior_turn(GAME_ID, PERSPECTIVE, settings)


def _turn_loads(stored_turns: object) -> TurnLoadService:
    return TurnLoadService(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        stored_turns=stored_turns,  # type: ignore[arg-type]
    )


def _planet_not_found(case: Case) -> object:
    stored_turns = MagicMock()
    stored_turns.get_turn_info.return_value = replace(case.turn(), planets=[])
    return _turn_loads(stored_turns).get_planet_from_turn(GAME_ID, PERSPECTIVE, TURN, 12)


def _pre_host_turn(case: Case) -> object:
    stored_turns = MagicMock()
    stored_turns.is_superseded_document.return_value = True
    return _turn_loads(stored_turns)._store_turn_rst(
        GAME_ID, PERSPECTIVE, TURN, {}, turn=case.turn()
    )


def _territory_movie_gap(case: Case) -> object:
    games = MagicMock()
    games.get_game_info.return_value = SimpleNamespace(game=SimpleNamespace(turn=1))
    movies = TerritoryMovieService(games, _turn_loads(_reader(MemoryAssetBackend())), MagicMock())
    return movies.for_perspective(GAME_ID, PERSPECTIVE, MagicMock())


def _homeworld_turn_not_stored(case: Case) -> object:
    service = HomeworldAssertionService(
        persistence=MagicMock(),
        load_turn=lambda _turn: None,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        rematerialize=MagicMock(),
    )
    return service.upsert_location_assertion(planet_id=12, turn_number=TURN)


def _homeworld_viewpoint_mismatch(case: Case) -> object:
    services = SimpleNamespace(
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        game_info=SimpleNamespace(players=[SimpleNamespace(id=PLAYER_ID)]),
    )
    return _durable_viewpoint_perspective(
        services,  # type: ignore[arg-type]
        viewpoint_player_id=PLAYER_ID,
    )


_GAME_WITHOUT_PLAYERS = SimpleNamespace(players=[])


def _archive(content: str) -> bytes:
    zip_bytes = io.BytesIO()
    with zipfile.ZipFile(zip_bytes, "w") as archive:
        archive.writestr(f"player{PERSPECTIVE}-turn{TURN}.trn", content)
    return zip_bytes.getvalue()


def _empty_ledger(player_id: int = PLAYER_ID) -> PersistedFleetLedger:
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=player_id),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True, prior_ledger_at_n_minus_1=True
        ),
    )


def _put_ledger(
    persisted: PersistedFleetLedger,
    persistence=None,
    **options: object,
) -> object:
    persistence = persistence or memory_fleet_persistence()
    return persistence.put_ledger(GAME_ID, PERSPECTIVE, TURN, PLAYER_ID, persisted, **options)


def _put_over_final_ledger(case: Case) -> object:
    persistence = memory_fleet_persistence()
    case.monkeypatch.setattr(
        "api.analytics.fleet.persistence.fleet_ledger_is_ensure_final", lambda *_, **__: True
    )
    _put_ledger(_empty_ledger(), persistence)
    return _put_ledger(
        _empty_ledger(), persistence, intent=FleetLedgerWriteIntent.REPLACE_NON_FINAL
    )


def _failed_file_write(case: Case) -> object:
    """A ``storage.put`` whose directory a peer keeps pruning, while fleet persists."""
    storage = open_file_storage_backend(case.tmp_path)

    def pruned(*_: object) -> int:
        raise FileNotFoundError

    case.monkeypatch.setattr(storage._document_store, "_write_replaced", pruned)
    return _put_ledger(_empty_ledger(), FleetSnapshotPersistenceService(storage))


def _stale_fleet_epoch(case: Case) -> object:
    services = MagicMock()
    services.persistence.player_invalidation_generation.return_value = 2
    return refuse_stale_fleet_epoch(
        services, FLEET_SCOPE, SimpleNamespace(player_invalidation_generation=1)
    )


def _fleet_ledger_chain(case: Case, turn: TurnInfo, load_turn=lambda _turn: None) -> object:
    persistence = memory_fleet_persistence()
    return chain._materialize_fleet_ledger_chain_for_player(
        persistence,
        GAME_ID,
        PERSPECTIVE,
        PLAYER_ID,
        turn,
        turns=fleet_turn_reads_over(load_turn),
        inference_materialization=None,
        coherence=chain._GapFillCoherence(persistence, GAME_ID, PERSPECTIVE, PLAYER_ID, 0),
        turn_context_cache={},
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )


def _fleet_chain_turn_missing(case: Case) -> object:
    """Stored turns with a hole: the walk needs turn 4, which is not stored."""
    turn = case.turn_with_player()
    stored = {3: case.turn_with_player(3)}
    return _fleet_ledger_chain(case, turn, stored.get)


def _fleet_no_ledger_to_advance(case: Case) -> object:
    return chain._materialize_and_persist_player_turn(
        MagicMock(),
        materialize_turn=TURN,
        player_id=PLAYER_ID,
        prior_persisted=None,
        prior_ledger=None,
        turn_context=SimpleNamespace(turn=case.turn_with_player()),  # type: ignore[arg-type]
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        turns=MagicMock(),
        inference_materialization=None,
    )


def _fleet_leaf(case: Case, persistence=None, turn_number: int = TURN) -> object:
    return chain.get_or_materialize_fleet_ledger_for_player(
        persistence or memory_fleet_persistence(),
        GAME_ID,
        PERSPECTIVE,
        PLAYER_ID,
        case.turn_with_player(turn_number),
        turns=fleet_turn_reads_over(lambda _turn: None),
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )


def _invalidated(*_: object, **__: object) -> object:
    raise chain._FleetSnapshotInvalidated


def _fleet_leaf_invalidated(case: Case) -> object:
    case.monkeypatch.setattr(chain, "_materialize_and_persist_player_turn", _invalidated)
    return _fleet_leaf(case, turn_number=1)


def _fleet_snapshot(case: Case) -> object:
    return chain._materialize_fleet_snapshot_chain(
        memory_fleet_persistence(),
        GAME_ID,
        PERSPECTIVE,
        case.turn(),
        turns=fleet_turn_reads_over(lambda _turn: None),
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )


def _fleet_snapshot_invalidated(case: Case) -> object:
    case.monkeypatch.setattr(chain, "_materialize_fleet_ledger_chain_for_player", _invalidated)
    return _fleet_snapshot(case)


def _fleet_snapshot_not_written(case: Case) -> object:
    case.monkeypatch.setattr(chain, "_materialize_fleet_ledger_chain_for_player", MagicMock())
    return _fleet_snapshot(case)


def _fleet_snapshot_not_durable(case: Case) -> object:
    return chain.require_fleet_snapshot(
        memory_fleet_persistence(), GAME_ID, PERSPECTIVE, case.turn()
    )


def _scores_revision_unsettled(case: Case) -> object:
    services = MagicMock()
    services.mask_overrides.revision.return_value = 2
    resolved = MagicMock()
    resolved.snapshot.mask_snapshot.revision = 1
    stubs = {
        "resolve_scores_services": services,
        "gather_scores_inference_snapshot": MagicMock(),
        "_scores_resolution_context": MagicMock(),
        "resolve_scores_export": resolved,
    }
    for name, value in stubs.items():
        case.monkeypatch.setattr(scores_exports, name, MagicMock(return_value=value))
    ctx = MagicMock()
    return scores_exports._scores_resolved(
        ctx,
        EXPORT_SCOPE,
        player_id=PLAYER_ID,
        over_cap=scores_exports.RevisionUnsettled.RAISE,
        turn=case.turn(),
    )


def _scores_epoch_moved(case: Case) -> object:
    services = MagicMock()
    case.monkeypatch.setattr(
        "api.analytics.scores.epoch.resolve_scores_services", lambda _: services
    )
    held = MagicMock()
    held.return_value.__enter__.return_value = 2
    held.return_value.__exit__.return_value = False
    services.mask_overrides.hold.return_value.__exit__.return_value = False
    case.monkeypatch.setattr("api.analytics.scores.epoch.scores_epoch_held", held)
    with ScoresEpochPersistGuard(MagicMock(), SCORES_SCOPE, epoch=1).admitted():
        return None


def _no_prior_turn_row_plan(case: Case) -> object:
    case.monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_stream_rows.resolve_inference_path",
        lambda *_, **__: NoPriorTurnPath(),
    )
    turn = case.turn()
    return build_inference_row_plan(
        score=turn.scores[0],
        turn=turn,
        player_id=PLAYER_ID,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )


def _first_reliable_row_unknown(case: Case) -> object:
    case.monkeypatch.setattr(
        "api.concepts.accelerated_scoreboard_split.reported_scoreboard_deltas", lambda *_: None
    )
    turn = case.turn()
    return first_reliable_row_deltas(replace(turn.scores[0], ownerid=PLAYER_ID), turn)


def _ensure_cycle(case: Case) -> object:
    return walk_dependency_tree(
        MagicMock(),
        "scores",
        EXPORT_SCOPE,
        visiting={("scores", EXPORT_SCOPE)},
        backfill_earlier_turns=False,
    )


def _visibility_turn_not_stored(case: Case) -> object:
    case.monkeypatch.setattr(
        type(VISIBILITY_PERSISTENCE_POLICY), "invalidation_generation", lambda *_: 0
    )
    ctx = MagicMock()
    ctx.load_turn.return_value = None
    scope = ComputeScope("visibility", GAME_ID, PERSPECTIVE, TURN)
    return build_visibility_coverage_job(scope, ctx=ctx)


def _raises(error: Exception) -> Trigger:
    """For an error whose text its class builds, or whose raise needs a whole running DAG."""

    def trigger(case: Case) -> object:
        raise error

    return trigger


_PATH_IN_MESSAGE = f"Document not found: '{TURN_KEY}'"

LISTED_ERRORS: dict[str, tuple[Trigger, type[PlanetsConsoleError]]] = {
    "stored turn not found": (_stored_turn_not_found, NotFoundError),
    "superseded turn": (_superseded_turn, NotFoundError),
    "no prior chain turn": (_no_prior_chain_turn, CoreAPIError),
    "planet not found": (_planet_not_found, NotFoundError),
    "pre-host turn": (_pre_host_turn, CoreAPIError),
    "territory movie gap": (_territory_movie_gap, NotFoundError),
    "homeworld turn not stored": (_homeworld_turn_not_stored, NotFoundError),
    "homeworld viewpoint mismatch": (_homeworld_viewpoint_mismatch, ValidationError),
    "invalid perspective": (
        lambda case: GameService.player_id_for_perspective(
            _GAME_WITHOUT_PLAYERS, PERSPECTIVE, GAME_ID
        ),
        ValidationError,
    ),
    "unknown player id": (
        lambda case: GameService.perspective_for_player_id(
            _GAME_WITHOUT_PLAYERS, PLAYER_ID, GAME_ID
        ),
        ValidationError,
    ),
    "archive entry not JSON": (lambda case: parse_load_all_zip(_archive("{")), ValidationError),
    "archive entry not an object": (
        lambda case: parse_load_all_zip(_archive("[]")),
        ValidationError,
    ),
    "fleet baseline player": (
        lambda case: chain.ensure_fleet_baseline_for_player(
            GAME_ID, PERSPECTIVE, case.turn(), PLAYER_ID
        ),
        ValidationError,
    ),
    "fleet chain turn missing": (_fleet_chain_turn_missing, NotFoundError),
    "fleet no ledger to advance": (_fleet_no_ledger_to_advance, ConflictError),
    "fleet leaf without prior": (_fleet_leaf, ConflictError),
    "fleet leaf invalidated": (_fleet_leaf_invalidated, CoreAPIError),
    "fleet snapshot invalidated": (_fleet_snapshot_invalidated, CoreAPIError),
    "fleet snapshot not written": (_fleet_snapshot_not_written, ConflictError),
    "fleet snapshot not durable": (_fleet_snapshot_not_durable, ValidationError),
    "fleet ledger of another player": (
        lambda case: _put_ledger(_empty_ledger(player_id=12)),
        ValidationError,
    ),
    "fleet put at a moved epoch": (
        lambda case: _put_ledger(_empty_ledger(), expected_player_epoch=7),
        DiscardedWorkRefused,
    ),
    "fleet put over a final ledger": (_put_over_final_ledger, DiscardedWorkRefused),
    "fleet put whose file write fails": (_failed_file_write, NotFoundError),
    "fleet stale epoch": (_stale_fleet_epoch, DiscardedWorkRefused),
    "fleet document not an object": (
        lambda case: read_json_object(MagicMock(get=lambda _key: []), LEDGER_KEY),
        ValidationError,
    ),
    "fleet ledger invariant": (
        lambda case: validate_fleet_ledger(
            FleetAcquisitionLedger(
                player_id=PLAYER_ID, records=[FleetShipRecord(record_id="a", disposition="lost")]
            )
        ),
        CoreAPIError,
    ),
    "fleet scores evidence open": (
        _raises(
            FleetScoresEvidenceOpenError(
                f"perspective {PERSPECTIVE} player {PLAYER_ID}", recovery=MagicMock()
            )
        ),
        CoreAPIError,
    ),
    "visibility turn not stored": (_visibility_turn_not_stored, NotFoundError),
    "visibility coverage missing": (
        lambda case: VisibilityPersistenceService(MemoryAssetBackend()).get_coverage(
            SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN
        ),
        VisibilityCoverageMissingError,
    ),
    "visibility put at a moved generation": (
        lambda case: VisibilityPersistenceService(MemoryAssetBackend()).put_coverage(
            SINGLE_TURN_COVERAGE,
            GAME_ID,
            PERSPECTIVE,
            TurnCoverage(turn=TURN, coverages={}),
            expected_generation=7,
        ),
        DiscardedWorkRefused,
    ),
    "scores revision unsettled": (_scores_revision_unsettled, ConflictError),
    "arrival fits no military value": (
        _raises(
            InferenceSearchInvariantError(
                f"No military value of acquired:warship:from:{PLAYER_ID} puts the solution "
                "in the solve window."
            )
        ),
        CoreAPIError,
    ),
    "scores epoch moved": (_scores_epoch_moved, DiscardedWorkRefused),
    "scores no prior turn": (_no_prior_turn_row_plan, CoreAPIError),
    "first reliable row unknown": (_first_reliable_row_unknown, CoreAPIError),
    "export ensure cycle": (_ensure_cycle, CoreAPIError),
    "persist recovery exhausted": (
        _raises(PersistDependencyRecoveryExhaustedError(SCORES_SCOPE)),
        CoreAPIError,
    ),
    "requester ended": (
        _raises(ComputeRequesterEndedError(ExecutionRef(SCORES_SCOPE, 0))),
        ConflictError,
    ),
    "turn stored invalidation": (
        _raises(
            TurnStoredInvalidationError(
                TurnWrite(game_id=GAME_ID, perspective=PERSPECTIVE, turn_number=TURN)
            )
        ),
        CoreAPIError,
    ),
    "rows superseded partially": (
        _raises(
            RowsSupersededPartially(RowsSuperseded.empty(GAME_ID), NotFoundError(_PATH_IN_MESSAGE))
        ),
        CoreAPIError,
    ),
}


def _storage_backends(tmp_path: Path) -> dict[str, object]:
    return {"memory": MemoryAssetBackend(), "file": open_file_storage_backend(tmp_path)}


STORAGE_CALLS: dict[str, Callable[..., object]] = {
    "get": lambda storage: storage.get(TURN_KEY),
    "delete": lambda storage: storage.delete(TURN_KEY),
    "list": lambda storage: storage.list(f"{TURN_KEY}/analytics"),
    "get unregistered": lambda storage: storage.get(f"unregistered/{PERSPECTIVE}"),
    "list unregistered": lambda storage: storage.list(f"unregistered/{PERSPECTIVE}"),
    "get nested": lambda storage: (
        storage.put(TURN_KEY, {}),
        storage.get(f"{TURN_KEY}/{PLAYER_ID}"),
    ),
    "delete nested": lambda storage: (
        storage.put(TURN_KEY, {}),
        storage.delete(f"{TURN_KEY}/{PLAYER_ID}"),
    ),
    "get index": lambda storage: (
        storage.put(TURN_KEY, []),
        storage.get(f"{TURN_KEY}/@{PLAYER_ID}"),
    ),
    "put under a list": lambda storage: (
        storage.put(TURN_KEY, []),
        storage.put(f"{TURN_KEY}/{PLAYER_ID}", 1),
    ),
    "put past a list's end": lambda storage: (
        storage.put(TURN_KEY, {"rows": []}),
        storage.put(f"{TURN_KEY}/rows/@{PLAYER_ID}", 1),
    ),
}


def _assert_slot_free(error: PlanetsConsoleError) -> str:
    """The error's internal message holds a slot number and its client text does not."""
    shown = client_error_detail(error, FALLBACK)
    assert any(number in str(error) for number in SLOT_NUMBERS), str(error)
    assert not any(number in shown for number in SLOT_NUMBERS), shown
    assert shown != FALLBACK
    return shown


@pytest.mark.parametrize(("trigger", "error_type"), LISTED_ERRORS.values(), ids=LISTED_ERRORS)
def test_a_listed_error_shows_no_slot_number(
    trigger, error_type, sample_turn, tmp_path, monkeypatch
):
    with pytest.raises(error_type) as raised:
        trigger(Case(sample_turn, tmp_path, monkeypatch))

    _assert_slot_free(raised.value)


@pytest.mark.parametrize("backend", ["memory", "file"])
@pytest.mark.parametrize("call", STORAGE_CALLS.values(), ids=STORAGE_CALLS)
def test_a_storage_error_shows_no_path(call, backend, tmp_path):
    with pytest.raises((NotFoundError, ValidationError)) as raised:
        call(_storage_backends(tmp_path)[backend])

    assert "games/" not in _assert_slot_free(raised.value)


def test_a_missing_stored_turn_names_the_turn(sample_turn, tmp_path, monkeypatch):
    with pytest.raises(NotFoundError) as raised:
        _stored_turn_not_found(Case(sample_turn, tmp_path, monkeypatch))

    assert client_error_detail(raised.value, FALLBACK) == "Turn 5 is not stored."
    assert str(raised.value) == _PATH_IN_MESSAGE


def test_a_failed_write_and_a_missing_document_read_differently(sample_turn, tmp_path, monkeypatch):
    with pytest.raises(NotFoundError) as failed_write:
        _failed_file_write(Case(sample_turn, tmp_path, monkeypatch))
    with pytest.raises(NotFoundError) as missing:
        MemoryAssetBackend().get(TURN_KEY)

    assert client_error_detail(failed_write.value, FALLBACK) == "Data could not be saved."
    assert client_error_detail(missing.value, FALLBACK) == "Stored data was not found."


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (CoreAPIError("internal", client_detail="shown"), "shown"),
        (DiscardedWorkRefused("internal"), DiscardedWorkRefused.client_detail),
        (DiscardedWorkRefused("internal", client_detail="shown"), "shown"),
        (CoreAPIError("own message"), "own message"),
        (CoreAPIError(), FALLBACK),
        (RuntimeError("internal"), FALLBACK),
        (None, FALLBACK),
    ],
)
def test_client_error_detail(error, shown):
    assert client_error_detail(error, FALLBACK) == shown


@pytest.mark.parametrize(
    ("error", "level", "has_traceback"),
    [
        (CoreAPIError("internal"), logging.ERROR, True),
        (RuntimeError("internal"), logging.ERROR, True),
        (NotFoundError("internal"), logging.INFO, False),
    ],
)
def test_a_withheld_error_is_logged(caplog, error, level, has_traceback):
    caplog.set_level(logging.INFO)

    log_withheld_error(logging.getLogger("test"), error, "shown", context="It failed")

    [record] = caplog.records
    assert record.getMessage() == "It failed: internal"
    assert record.levelno == level
    assert (record.exc_info is not None) is has_traceback


def test_an_error_shown_as_it_is_is_not_logged(caplog):
    caplog.set_level(logging.INFO)

    log_withheld_error(logging.getLogger("test"), CoreAPIError("shown"), "shown", context="It")

    assert caplog.records == []


WITHHELD = ConflictError(f"perspective {PERSPECTIVE}", client_detail="slot-free")


def _failing_iterator():
    raise WITHHELD


@pytest.mark.parametrize(
    "stream", [stream_fleet_table_ndjson, stream_inference_ndjson, stream_load_all_turns]
)
def test_a_stream_wrapper_withholds_and_logs_once(stream, caplog):
    [line] = stream(_failing_iterator)

    assert json.loads(line)["type"] == "error"
    assert json.loads(line)["detail"] == "slot-free"
    [record] = caplog.records
    assert record.exc_info[1] is WITHHELD


async def _handled(error: Exception) -> tuple[int, dict[str, object]]:
    handler = make_http_exception_handler(CoreAPIError)
    response = await handler(MagicMock(), error)
    return response.status_code, json.loads(response.body)


def test_the_http_handler_withholds_and_logs_once(caplog):
    status, body = asyncio.run(_handled(WITHHELD))

    assert (status, body) == (409, {"detail": "slot-free"})
    [record] = caplog.records
    assert record.exc_info[1] is WITHHELD


def test_the_http_handler_hides_a_non_package_error(caplog):
    error = RuntimeError(f"perspective {PERSPECTIVE}")

    status, body = asyncio.run(_handled(error))

    assert (status, body) == (500, {"detail": INTERNAL_ERROR_DETAIL})
    assert len(caplog.records) == 1


NODE_FAILURES = [
    pytest.param(
        PersistDependencyRecoveryExhaustedError(SCORES_SCOPE),
        PersistDependencyRecoveryExhaustedError.client_detail,
        id="recovery exhausted",
    ),
    pytest.param(
        NotFoundError(_PATH_IN_MESSAGE, client_detail="Data could not be saved."),
        "Data could not be saved.",
        id="storage put failed",
    ),
    pytest.param(ValueError(f"perspective {PERSPECTIVE}"), None, id="non-package error"),
    pytest.param(CoreAPIError("own message"), "own message", id="message shown as it is"),
]


def _failed(scope: ComputeScope, error: Exception) -> ScopeLifecycleSnapshot:
    return ScopeLifecycleSnapshot(
        scope=scope, state="failed", execution_generation=0, result_wire=None, error=error
    )


def _withheld_records(caplog: pytest.LogCaptureFixture, message: str) -> int:
    return sum(message in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(("error", "shown"), NODE_FAILURES)
def test_a_failed_fleet_node_tells_every_row_and_logs_once(
    error, shown, caplog, make_fleet_table_stream_scheduler, monkeypatch
):
    caplog.set_level(logging.INFO)
    scheduler = make_fleet_table_stream_scheduler()
    sessions = [
        SimpleNamespace(player_id=PLAYER_ID, game_id=GAME_ID, perspective=PERSPECTIVE)
        for _ in range(2)
    ]
    monkeypatch.setattr(
        scheduler,
        "_runs",
        {
            str(number): SimpleNamespace(session=session, host_turn_number=TURN)
            for number, session in enumerate(sessions)
        },
    )
    emitted: list[str] = []
    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_scheduler._emit_fleet_materialization_error",
        lambda _session, *, detail: emitted.append(detail),
    )

    scheduler._on_orchestrator_scope_outcome(_failed(FLEET_SCOPE, error))

    expected = shown or "Fleet ledger materialization failed"
    assert emitted == [expected, expected]
    assert _withheld_records(caplog, str(error)) == (0 if expected == str(error) else 1)
    scheduler._runs.clear()


@pytest.mark.parametrize("has_run", [True, False], ids=["matching run", "orphan"])
@pytest.mark.parametrize(("error", "shown"), NODE_FAILURES)
def test_a_failed_scores_node_tells_the_open_row_and_logs_once(
    error, shown, has_run, caplog, make_inference_scheduler, monkeypatch
):
    caplog.set_level(logging.INFO)
    scheduler = make_inference_scheduler(worker_count=0)
    session = SimpleNamespace(run_id="run", improves_stored_row=False)
    monkeypatch.setattr(scheduler, "_open_stream_session_for_scope", lambda _scope: session)
    monkeypatch.setattr(scheduler, "_controller_for_compute_scope", lambda _scope: MagicMock())
    monkeypatch.setattr(
        scheduler, "_run_ids_at_root_scope_locked", lambda _scope: ["run"] if has_run else []
    )
    monkeypatch.setattr(
        scheduler, "_adapter_row_run", lambda _run_id: SimpleNamespace(session=session)
    )
    terminals: list[RowFailed] = []

    def deliver_once(_session, event, _trigger, *, finalize) -> bool:
        if not terminals:
            terminals.append(event)
        return True

    monkeypatch.setattr(scheduler, "_emit_domain_terminal", deliver_once)

    scheduler._on_orchestrator_scope_outcome(_failed(SCORES_SCOPE, error))

    expected = shown or "Inference tier solve failed"
    assert terminals == [RowFailed(detail=expected)]
    assert _withheld_records(caplog, str(error)) == (0 if expected == str(error) else 1)


def test_an_admission_submit_that_fails_on_the_lane_logs_what_its_row_withholds(caplog):
    controller = RecordingController(stream_token="token", player_ids=(PLAYER_ID,))
    orchestrator = MagicMock()
    orchestrator.run_deferring_turn_fetch.side_effect = lambda _accept, *, on_deferred_failure: (
        on_deferred_failure(WITHHELD)
    )
    submit = AdmissionSubmit(run_id="run", accept=MagicMock(), orchestrator=orchestrator)

    controller.run_admission_submit(
        AdmissionAttempt(player_id=PLAYER_ID, number=1), AdmissionDispatch(admission_submit=submit)
    )

    [record] = caplog.records
    assert record.exc_info[1] is WITHHELD
    assert controller.released == ["run"]
