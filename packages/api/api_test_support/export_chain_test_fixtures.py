"""Fixtures for scores/fleet export ensure-chain tests."""

from __future__ import annotations

import copy
import hashlib
import json
import pickle
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from api.analytics.export_context import AnalyticQueryContext, make_analytic_query_context
from api.analytics.fleet.chain import (
    _materialize_fleet_snapshot_chain,
)
from api.analytics.fleet.held_solutions import (
    FleetInferenceMaterialization,
    FleetInferenceSupport,
)
from api.analytics.fleet.injected_services import FleetComputeServices
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import (
    persisted_fleet_ledger_from_json,
    persisted_fleet_ledger_to_json,
)
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.search_effort import (
    DEFAULT_SEARCH_EFFORT_LEVEL,
    SearchEffortLevel,
)
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores.export_services import ScoresExportContext
from api.analytics.scores.hull_mask_overrides import HullMaskOverrides
from api.analytics.turn_roster import iter_turn_players
from api.compute.runtime import peek_compute_orchestrator
from api.compute.scope_node_view import ScopeNodeViews
from api.concepts.accelerated_scoreboard import accelerated_ensure_floor
from api.errors import NotFoundError
from api.models.game import GameSettings, TurnInfo
from api.serialization.backfill_earlier_turns import (
    backfill_earlier_turns_document,
    backfill_earlier_turns_store_key,
)
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.serialization.turn import turn_info_from_json, turn_info_to_json
from api.services.credential_service import CredentialService
from api.services.game_service import GameService
from api.services.in_flight_orchestrator import ResolvingScopeNodeViews
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.stored_turn_info_reader import StoredTurnInfoReader, TurnSettingsReader
from api.services.turn_load_service import TurnLoadService
from api.storage.base import StorageBackend
from api.storage.memory_asset import MemoryAssetBackend

from api_test_support.fleet_compute_services_helpers import (
    build_ephemeral_fleet_compute_services,
    turn_chain_through,
    turn_chain_with_empty_earlier_boards,
)
from api_test_support.game_info_test_helpers import host_processed_turn_as

GAME_ID = 628580

# Resolves the process orchestrator on every query, as ``TurnAnalyticService``
# does in production: a test that walks on the process orchestrator sees that
# walk's nodes, and a test with no process orchestrator sees none.
PROCESS_SCOPE_NODE_VIEWS = ResolvingScopeNodeViews(peek_compute_orchestrator)


@dataclass(frozen=True)
class ExportSeedContext:
    """Minimal context for ``seed_fleet_unwind_through``."""

    game_id: int
    perspective: int
    load_turn: Callable[[int], object | None]
    export_services: Mapping[str, object]


def memory_fleet_persistence() -> FleetSnapshotPersistenceService:
    """Fleet ledger persistence over a fresh memory backend."""
    return FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))


def _no_fleet_term(
    game_id: int, perspective: int, player_id: int, fleet_turn: int, /
) -> AbstractContextManager[int]:
    del game_id, perspective, player_id, fleet_turn
    return nullcontext(0)


def fixed_turn_settings(settings: GameSettings) -> TurnSettingsReader:
    """A settings reader that answers ``settings`` for every turn.

    Tests pass their own turn's settings: ``acceleratedturns``, the field the
    scores and fleet chains read, is the same on every turn of a game.
    """

    def read_turn_settings(game_id: int, perspective: int, turn_number: int, /) -> GameSettings:
        del game_id, perspective, turn_number
        return settings

    return read_turn_settings


def turn_settings_from(load_turn: Callable[[int], TurnInfo | None]) -> TurnSettingsReader:
    """A settings reader over a test's stored turns; a turn ``load_turn`` lacks raises."""

    def read_turn_settings(game_id: int, perspective: int, turn_number: int, /) -> GameSettings:
        turn = load_turn(turn_number)
        if turn is None:
            raise NotFoundError(
                f"turn {turn_number} of game {game_id} perspective {perspective} is not stored"
            )
        return turn.settings

    return read_turn_settings


def _no_stored_turns(game_id: int, perspective: int, turn_number: int, /) -> GameSettings:
    raise NotFoundError(
        f"turn {turn_number} of game {game_id} perspective {perspective} is not stored"
    )


# The settings reader of a test that stores no turns.
NO_STORED_TURNS: TurnSettingsReader = _no_stored_turns


@dataclass(frozen=True)
class SettingsOnlyTurnFacts:
    """Stored-turn facts over a settings reader, for tests whose turn writes never widen.

    No board depends on its prior and no turn has owners or players, so a turn
    write invalidates host turns W and W-1 only and bumps no fleet epoch. A test
    of the widening or the opening-turn roster bump passes a
    ``StoredTurnInfoReader`` over its stored turns.
    """

    read_settings: TurnSettingsReader

    def settings(self, game_id: int, perspective: int, turn_number: int) -> GameSettings:
        return self.read_settings(game_id, perspective, turn_number)

    def board_depends_on_prior(self, game_id: int, perspective: int, turn_number: int) -> bool:
        del game_id, perspective, turn_number
        return False

    def board_owner_ids(self, game_id: int, perspective: int, turn_number: int) -> frozenset[int]:
        del game_id, perspective, turn_number
        return frozenset()

    def roster_player_ids(self, game_id: int, perspective: int, turn_number: int) -> frozenset[int]:
        del game_id, perspective, turn_number
        return frozenset()


def scores_export_context(
    *,
    fleet_persistence: FleetSnapshotPersistenceService | None,
    turn_settings: TurnSettingsReader,
    storage: StorageBackend | None = None,
    search_effort_level: SearchEffortLevel = DEFAULT_SEARCH_EFFORT_LEVEL,
    **fields: Any,
) -> ScoresExportContext:
    """A scores export bundle with its own hull mask overrides over ``storage``.

    Each call builds a fresh override store (over a fresh memory backend when
    ``storage`` is omitted), so contexts from separate calls never share mask
    revisions. A test that needs shared revisions reuses one context or builds
    it from a service stack. A mask change sweeps the bundle's ``persistence``,
    or row persistence over the same backend when none is given.

    The epoch's fleet term reads ``fleet_persistence``'s turn generations. A
    test with fleet services passes their persistence; a test with none passes
    ``None`` and the fleet term is always 0. ``turn_settings`` reads the
    test's own turn settings. Every game reads as ``search_effort_level``.
    """
    backend = storage if storage is not None else MemoryAssetBackend(initial={})
    fleet_term = (
        fleet_persistence.held_turn_generation if fleet_persistence is not None else _no_fleet_term
    )
    stored_rows = fields.get("persistence") or InferenceRowPersistenceService(backend)
    return ScoresExportContext(
        mask_overrides=HullMaskOverrides(backend, stored_rows=stored_rows),
        fleet_term=fleet_term,
        turn_settings=turn_settings,
        search_effort_level=lambda _game_id: search_effort_level,
        **fields,
    )


def scheduler_inference_support(
    scheduler: InferenceRowScheduler,
    fleet_persistence: FleetSnapshotPersistenceService,
    *,
    turn_settings: TurnSettingsReader,
) -> FleetInferenceSupport:
    """Fleet's scores inference access over ``scheduler`` and a fresh row store.

    The scores epoch's fleet term reads ``fleet_persistence``, which the caller
    also gives the fleet services it builds.
    """
    return FleetInferenceSupport(
        scores_services=scores_export_context(
            fleet_persistence=fleet_persistence,
            persistence=InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
            scheduler=scheduler,
            turn_settings=turn_settings,
        ),
    )


def stored_rows_inference_materialization(
    turn: TurnInfo,
    persistence: InferenceRowPersistenceService,
) -> FleetInferenceMaterialization:
    """Fleet's scores refinement over the rows already stored in ``persistence``.

    ``load_turn`` returns ``turn`` for every turn number and there are no fleet
    services, so the scores epoch's fleet term is always 0.
    """
    return FleetInferenceMaterialization(
        inference=FleetInferenceSupport(
            scores_services=scores_export_context(
                fleet_persistence=None,
                persistence=persistence,
                turn_settings=fixed_turn_settings(turn.settings),
            ),
        ),
        load_turn=lambda _turn_number: turn,
    )


def enable_backfill_earlier_turns(ctx) -> None:
    """Turn on the recursive final-fleet chain for one query context.

    The product default is off. Tests of that chain opt in here.
    """
    services = ctx.export_services["fleet"]
    services.persistence._storage.put(
        backfill_earlier_turns_store_key(ctx.game_id),
        backfill_earlier_turns_document(True),
    )


def export_chain_query_context(
    sample_turn,
    *,
    persistence: InferenceRowPersistenceService | None = None,
    scheduler: InferenceRowScheduler | None = None,
    stored_turns: dict[int, object] | None = None,
    seed_fleet_prerequisites_for: int | Iterable[int] | None = None,
):
    """Scores + fleet query context with a full 1..T turn chain.

    ``seed_fleet_prerequisites_for`` seeds what ``seed_fleet_unwind_through``
    seeds for those players. The scores rows go to ``persistence``; the fleet
    ledgers are replayed from ``seeded_fleet_chain``.
    """
    turns = stored_turns if stored_turns is not None else turn_chain_through(sample_turn)
    fleet_persistence = memory_fleet_persistence()
    ctx = _export_chain_context(
        sample_turn,
        turns,
        persistence=persistence,
        scheduler=scheduler,
        fleet_persistence=fleet_persistence,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    if seed_fleet_prerequisites_for is not None:
        player_ids = _seed_player_ids(seed_fleet_prerequisites_for)
        through_turn = sample_turn.settings.turn
        _put_seed_scores_rows(
            ctx,
            _seeded_turns(ctx, through_turn=through_turn),
            player_ids=player_ids,
        )
        for ledger_write in seeded_fleet_chain(sample_turn, turns, player_ids=player_ids):
            ledger_write.replay(fleet_persistence)
    return ctx


def _export_chain_context(
    sample_turn,
    turns: dict[int, object],
    *,
    persistence: InferenceRowPersistenceService | None,
    scheduler: InferenceRowScheduler | None,
    fleet_persistence: FleetSnapshotPersistenceService,
    scope_views: ScopeNodeViews,
) -> AnalyticQueryContext:
    perspective_id = sample_turn.player.id

    def load_turn(turn_number: int):
        return turns.get(turn_number)

    scheduler_field = {} if scheduler is None else {"scheduler": scheduler}
    scores_services = scores_export_context(
        fleet_persistence=fleet_persistence,
        persistence=persistence,
        **scheduler_field,
        turn_settings=fixed_turn_settings(sample_turn.settings),
    )

    fleet_services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=fleet_persistence,
        game_id=GAME_ID,
        perspective=perspective_id,
        stored_turns=turns,
        inference=FleetInferenceSupport(scores_services=scores_services),
        scope_views=scope_views,
    )

    return make_analytic_query_context(
        sample_turn,
        TurnAnalyticsOptions(),
        load_turn=load_turn,
        export_services={
            "scores": scores_services,
            "fleet": fleet_services,
        },
        game_id=GAME_ID,
        perspective=perspective_id,
        read_backfill_earlier_turns=fleet_services.persistence.backfill_earlier_turns_enabled,
    )


@dataclass(frozen=True)
class SeededLedgerWrite:
    """One ``put_ledger`` call of a seeded fleet chain, its ledger held as stored wire."""

    game_id: int
    perspective: int
    turn_number: int
    player_id: int
    persisted_wire: dict[str, Any]
    options: Mapping[str, Any]

    def replay(self, persistence: FleetSnapshotPersistenceService) -> None:
        """Make the same ``put_ledger`` call on ``persistence``."""
        result = persistence.put_ledger(
            self.game_id,
            self.perspective,
            self.turn_number,
            self.player_id,
            persisted_fleet_ledger_from_json(copy.deepcopy(self.persisted_wire)),
            **self.options,
        )
        if result.deferred_notification is not None:
            result.deferred_notification()


class _RecordingFleetPersistence(FleetSnapshotPersistenceService):
    """Fleet persistence that keeps each ``put_ledger`` call that wrote, in order."""

    def __init__(self, storage: StorageBackend) -> None:
        super().__init__(storage)
        self.ledger_writes: list[SeededLedgerWrite] = []

    def put_ledger(self, game_id, perspective, turn_number, player_id, persisted, **options):
        persisted_wire = persisted_fleet_ledger_to_json(persisted)
        result = super().put_ledger(
            game_id, perspective, turn_number, player_id, persisted, **options
        )
        self.ledger_writes.append(
            SeededLedgerWrite(
                game_id=game_id,
                perspective=perspective,
                turn_number=turn_number,
                player_id=player_id,
                persisted_wire=persisted_wire,
                options=dict(options),
            )
        )
        return result


class _NoScopeNodes:
    """Scope node views of an orchestrator that holds no nodes."""

    def peek_scope_view(self, scope):
        del scope


# The seeded chain for one (turn chain, players) pair, built once per process.
_SEEDED_FLEET_CHAINS: dict[tuple[bytes, tuple[int, ...]], tuple[SeededLedgerWrite, ...]] = {}


def seeded_fleet_chain(
    sample_turn,
    turns: dict[int, object],
    *,
    player_ids: tuple[int, ...],
) -> tuple[SeededLedgerWrite, ...]:
    """The fleet ledger writes ``seed_fleet_unwind_through`` makes for this turn chain.

    The chain is seeded once per process in its own context: an empty scores row
    store, a scheduler with no rows, and no orchestrator nodes. Replaying the
    writes, in order, onto an empty fleet persistence leaves the same ledger
    files and the same invalidation generations as seeding it directly.
    """
    key = (_turn_chain_digest(sample_turn, turns), player_ids)
    seeded = _SEEDED_FLEET_CHAINS.get(key)
    if seeded is None:
        recording = _RecordingFleetPersistence(MemoryAssetBackend(initial={}))
        seed_ctx = _export_chain_context(
            sample_turn,
            turns,
            persistence=InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
            scheduler=InferenceRowScheduler(defer_orchestrator_submit=True),
            fleet_persistence=recording,
            scope_views=_NoScopeNodes(),
        )
        seed_fleet_unwind_through(
            seed_ctx,
            through_turn=sample_turn.settings.turn,
            player_id=player_ids,
        )
        seeded = tuple(recording.ledger_writes)
        _SEEDED_FLEET_CHAINS[key] = seeded
    return seeded


def _turn_chain_digest(sample_turn, turns: dict[int, object]) -> bytes:
    chain = (sample_turn, sorted(turns.items()))
    return hashlib.sha256(pickle.dumps(chain)).digest()


def seed_fleet_unwind_through(
    ctx: ExportSeedContext | AnalyticQueryContext,
    *,
    through_turn: int,
    player_id: int | Iterable[int],
) -> None:
    """Persist terminal scores rows and fleet snapshots for turns 1..through_turn-1.

    Every scores row is written first, so one roster gap-fill pass to the last
    seeded turn writes each player's ledgers once. A player without seeded
    scores rows never reaches an ensure-final ledger, so a pass per turn would
    rewrite that player's chain from the floor every time. Turns below the
    accelerated ensure floor get their own pass, since a pass that starts at the
    floor does not write them.
    """
    player_ids = _seed_player_ids(player_id)
    fleet_services = ctx.export_services["fleet"]
    if not isinstance(fleet_services, FleetComputeServices):
        raise TypeError("seed_fleet_unwind_through requires FleetComputeServices on ctx")

    last_seeded_turn = through_turn - 1
    if last_seeded_turn < 1:
        return
    seeded_turns = _seeded_turns(ctx, through_turn=through_turn)
    _put_seed_scores_rows(ctx, seeded_turns, player_ids=player_ids)

    floor = accelerated_ensure_floor(seeded_turns[last_seeded_turn].settings, last_seeded_turn)
    below_floor_turn = floor - 1
    for gap_fill_turn in sorted({below_floor_turn, last_seeded_turn} - {0}):
        _materialize_fleet_snapshot_chain(
            fleet_services.persistence,
            ctx.game_id,
            ctx.perspective,
            seeded_turns[gap_fill_turn],
            turns=fleet_services,
            inference_materialization=fleet_services.inference_materialization,
            scope_views=fleet_services.scope_views,
        )


def _seed_player_ids(player_id: int | Iterable[int]) -> tuple[int, ...]:
    return (player_id,) if isinstance(player_id, int) else tuple(player_id)


def _seeded_turns(
    ctx: ExportSeedContext | AnalyticQueryContext, *, through_turn: int
) -> dict[int, TurnInfo]:
    seeded_turns = {}
    for turn_number in range(1, through_turn):
        turn = ctx.load_turn(turn_number)
        if turn is None:
            raise RuntimeError(f"seed_fleet_unwind_through missing stored turn {turn_number}")
        seeded_turns[turn_number] = turn
    return seeded_turns


def _put_seed_scores_rows(
    ctx: ExportSeedContext | AnalyticQueryContext,
    seeded_turns: dict[int, TurnInfo],
    *,
    player_ids: tuple[int, ...],
) -> None:
    scores_services = ctx.export_services["scores"]
    if scores_services.persistence is None:
        raise RuntimeError("seed_fleet_unwind_through requires scores persistence")
    for turn_number in seeded_turns:
        for row_player_id in player_ids:
            scores_services.persistence.put_row_without_notify(
                ctx.game_id,
                ctx.perspective,
                turn_number,
                row_player_id,
                PersistedInferenceRow(
                    status=STATUS_EXACT,
                    summary="seed",
                    solution_count=0,
                    is_complete=True,
                    solutions=[],
                ),
            )


def seed_storage_analytics_fixture(
    storage: StorageBackend,
    *,
    assets_dir: Path,
    host_turn: int,
    game_id: int = GAME_ID,
    perspective: int = 1,
    seed_player_ids: tuple[int, ...] | None = None,
) -> None:
    """Seed game info, turns 1..host_turn, and durable fleet/scores through host_turn.

    Table/map ``compute()`` reads persistence after ensure. Callers that stub
    ensure (BFF shape tests) still need a durable host-turn fleet snapshot.
    """
    with open(assets_dir / "game_info_sample.json") as handle:
        storage.put(f"games/{game_id}/info", json.load(handle))

    with open(assets_dir / "turn_sample.json") as handle:
        sample_turn = turn_info_from_json(json.load(handle))

    host_turn_info = host_processed_turn_as(sample_turn, host_turn)
    stored_turns = turn_chain_with_empty_earlier_boards(host_turn_info)
    for turn_number, turn_info in stored_turns.items():
        storage.put(
            f"games/{game_id}/{perspective}/turns/{turn_number}",
            turn_info_to_json(turn_info),
        )

    credentials = CredentialService(storage)
    games = GameService(storage, credentials)
    stored_turns = StoredTurnInfoReader(storage)
    turns = TurnLoadService(storage, credentials, games, stored_turns=stored_turns)

    def load_turn(turn_number: int):
        try:
            return turns.get_turn_info(game_id, perspective, turn_number)
        except OSError, ValueError, KeyError, NotFoundError:
            return None

    inference_persistence = InferenceRowPersistenceService(storage)
    fleet_persistence = FleetSnapshotPersistenceService(storage)
    scores_services = scores_export_context(
        fleet_persistence=fleet_persistence,
        storage=storage,
        persistence=inference_persistence,
        turn_settings=stored_turns.settings,
    )
    fleet_services = FleetComputeServices(
        persistence=fleet_persistence,
        game_id=game_id,
        perspective=perspective,
        load_turn=load_turn,
        ship_id_census=partial(turns.ship_id_census, game_id, perspective),
        opening_starter_evidence=partial(turns.opening_starter_evidence, game_id, perspective),
        inference_materialization=FleetInferenceMaterialization(
            inference=FleetInferenceSupport(scores_services=scores_services),
            load_turn=load_turn,
        ),
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    if seed_player_ids is None:
        ambient_turn = turns.get_turn_info(game_id, perspective, host_turn)
        seed_player_ids = tuple(player.id for player in iter_turn_players(ambient_turn))
    seed_fleet_unwind_through(
        ExportSeedContext(
            game_id=game_id,
            perspective=perspective,
            load_turn=load_turn,
            export_services={
                "scores": scores_services,
                "fleet": fleet_services,
            },
        ),
        through_turn=host_turn + 1,
        player_id=seed_player_ids,
    )
