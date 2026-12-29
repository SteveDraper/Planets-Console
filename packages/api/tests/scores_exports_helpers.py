"""Shared fixtures and helpers for scores export tests."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from api.analytics.export_context import (
    AnalyticQueryContext,
    backfill_earlier_turns_disabled,
    make_analytic_query_context,
)
from api.analytics.export_types import ExportScope
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.military_score_inference.hull_catalog_mask import resolve_hull_catalog_mask
from api.analytics.military_score_inference.inference_scheduler import (
    InferenceRowScheduler,
    StepAdmission,
)
from api.analytics.military_score_inference.inference_stream_rows import (
    ImmediateRowAdmission,
    InferenceRowPlan,
    RowStreamAdmission,
    build_inference_row_plan,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.models import (
    InferenceSolution,
    InferenceSolutionAction,
    InferenceSolutionShipBuild,
)
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.military_score_inference.tier_ladder_registration import (
    StreamBoundRegistration,
    TierLadderRegistration,
)
from api.analytics.military_score_inference.tier_policy import (
    InferenceTierPolicyStep,
    search_effort_limits_with_scaled_steps,
)
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores.export_precedence import ScoresExportResolutionContext
from api.analytics.scores.export_snapshot import ScoresInferenceSnapshot
from api.analytics.scores.exports import EXPORT_CATALOG
from api.analytics.scores.hull_mask_overrides import HullMaskSnapshot
from api.analytics.scores.scheduler_ladder_view import SchedulerLadderView
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.models.game import TurnInfo
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import fixed_turn_settings, scores_export_context
from api_test_support.fleet_compute_services_helpers import turn_chain_through
from api_test_support.game_info_test_helpers import host_processed_turn_as

from tests.submission_open_helpers import live_execution

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"
GAME_ID = 628580

# The scores epoch of every scope in a fresh export context: no hull mask
# change and no fleet@(N-1) bump.
FRESH_SCORES_EPOCH = 0


class AdmitEveryWrite:
    """A scores persist guard that admits every write, for tests of row building."""

    @contextmanager
    def admitted(self) -> Iterator[None]:
        yield


ADMIT_EVERY_WRITE = AdmitEveryWrite()

# What a persisted row records in a test that is not about its search effort.
FINISHED_SEARCH_EFFORT = RowSearchEffort(DEFAULT_SEARCH_EFFORT_LEVEL, is_cut_off=False)

# The context of a persist in a test that is not about its evidence stamp: with no
# fleet on it, the row is stored without one.
NO_FLEET_QUERY_CONTEXT = AnalyticQueryContext(
    game_id=GAME_ID,
    perspective=1,
    ambient_turn=1,
    options=TurnAnalyticsOptions(),
    load_turn=lambda _turn_number: None,
    export_registry={},
)

# The step a direct ``admit_scores_export_work`` call admits from: execution 1, always live.
LIVE_STEP = StepAdmission(execution_generation=1, is_execution_live=live_execution)


def schedule_connect_row(
    scheduler: InferenceRowScheduler,
    *,
    stream_token: str | None = None,
    **plan_fields: object,
) -> tuple[InferenceRowPlan, TierLadderRegistration]:
    """Register a row as a table-stream connect does: plan, then ``enqueue_tier_ladder``.

    ``plan_fields`` are ``build_inference_row_plan``'s other arguments. Nothing is
    accepted: a stream-bound caller runs ``accept_stream_bound`` itself.
    """
    plan = build_inference_row_plan(search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL, **plan_fields)
    registration = scheduler.enqueue_tier_ladder(
        plan.session, orchestration=plan.orchestration, stream_token=stream_token
    )
    return plan, registration


def accept_stream_bound(registration: TierLadderRegistration) -> None:
    """Run a stream-bound registration's accept on the caller, as a stream's admission does."""
    assert isinstance(registration, StreamBoundRegistration)
    registration.admission_submit.accept()


@pytest.fixture
def memory_backend():
    backend = MemoryAssetBackend(initial={})
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        backend.put("games/628580/info", json.load(handle))
    with open(ASSETS_DIR / "turn_sample.json") as handle:
        backend.put("games/628580/1/turns/111", json.load(handle))
    return backend


@pytest.fixture
def persistence(memory_backend):
    return InferenceRowPersistenceService(memory_backend)


def perspective(sample_turn) -> int:
    return sample_turn.player.id


def first_player_id(sample_turn) -> int:
    """RST scoreboard first row; often the viewpoint owner. Use
    ``inference_target_player_id`` for scores ``tier_solve`` / ensure tests.
    """
    return sample_turn.scores[0].ownerid


def inference_target_player_id(sample_turn) -> int:
    """First scoreboard owner that is not the shell viewpoint.

    Viewpoint-owner rows are inference admission skips and must not be used as
    the default target for scores ``tier_solve`` / ensure tests.
    """
    viewpoint = sample_turn.player.id
    for score in sample_turn.scores:
        if score.ownerid != viewpoint:
            return score.ownerid
    return sample_turn.scores[0].ownerid


def minimal_scores_export_resolution_context(
    sample_turn,
    *,
    scoreboard_turn: int = 1,
    player_id: int | None = None,
) -> ScoresExportResolutionContext:
    """Context for unit tests that do not exercise functional host-turn backfill.

    scoreboard_turn defaults to 1 so scoreboard_host_turn is None and functional
    resolution is skipped unless a test overrides scoreboard_turn.
    """
    pid = player_id if player_id is not None else first_player_id(sample_turn)
    score = next((row for row in sample_turn.scores if row.ownerid == pid), None)
    return ScoresExportResolutionContext(
        scoreboard_turn=scoreboard_turn,
        turn=sample_turn,
        player_id=pid,
        load_scoreboard_turn=lambda _: None,
        get_persisted_row=None,
        player_score=score,
    )


def scores_inference_snapshot(
    *,
    persisted_row: PersistedInferenceRow | None = None,
    stream_admission: RowStreamAdmission | None = None,
    ensure_sync_admission: ImmediateRowAdmission | None = None,
    scheduler: SchedulerLadderView | None = None,
    globally_paused: bool = False,
) -> ScoresInferenceSnapshot:
    """A snapshot as gathered in a fresh export context (mask revision 0, no override)."""
    return ScoresInferenceSnapshot(
        persisted_row=persisted_row,
        stream_admission=stream_admission,
        ensure_sync_admission=ensure_sync_admission,
        scheduler=scheduler,
        globally_paused=globally_paused,
        mask_snapshot=HullMaskSnapshot(revision=0, user_override=None),
        scores_epoch=FRESH_SCORES_EPOCH,
    )


def stream_scope_for_turn(
    sample_turn,
    *,
    game_id: int = GAME_ID,
    turn_number: int | None = None,
    perspective_id: int | None = None,
) -> InferenceStreamScope:
    return InferenceStreamScope(
        game_id=game_id,
        perspective=perspective_id if perspective_id is not None else perspective(sample_turn),
        turn_number=turn_number if turn_number is not None else sample_turn.settings.turn,
    )


def scores_query_context(
    sample_turn,
    *,
    persistence: InferenceRowPersistenceService | None = None,
    scheduler: InferenceRowScheduler | None = None,
    stored_turns: dict[int, object] | None = None,
    fleet_persistence: FleetSnapshotPersistenceService | None = None,
):
    """Scores-only query context; default stored turns are the ambient turn only.

    The scores epoch's fleet term reads ``fleet_persistence``, and is always 0 without it.
    """
    turn_number = sample_turn.settings.turn
    turns = stored_turns if stored_turns is not None else {turn_number: sample_turn}

    def load_turn(turn_number: int):
        return turns.get(turn_number)

    scheduler_field = {} if scheduler is None else {"scheduler": scheduler}
    scores_services = scores_export_context(
        fleet_persistence=fleet_persistence,
        persistence=persistence,
        **scheduler_field,
        turn_settings=fixed_turn_settings(sample_turn.settings),
    )

    return make_analytic_query_context(
        sample_turn,
        TurnAnalyticsOptions(),
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
        load_turn=load_turn,
        export_services={
            "scores": scores_services,
        },
        read_backfill_earlier_turns=backfill_earlier_turns_disabled,
    )


def minimal_stream_query_context(
    turn,
    *,
    game_id: int = GAME_ID,
    perspective: int = 1,
):
    """Leader ctx for tests that admit a scores stream without factory wiring.

    It carries a scores bundle on a fresh memory backend, as the factory ctx
    carries the backend's.
    """
    return make_analytic_query_context(
        turn,
        TurnAnalyticsOptions(),
        game_id=game_id,
        perspective=perspective,
        export_services={
            SCORES_ANALYTIC_ID: scores_export_context(
                fleet_persistence=None, turn_settings=fixed_turn_settings(turn.settings)
            )
        },
        read_backfill_earlier_turns=backfill_earlier_turns_disabled,
    )


def prior_turn_chain(sample_turn, *, prior_turn: int = 110):
    """The stored chain through ``sample_turn``, with its ``prior_turn`` and the turn before."""
    stored_turns = turn_chain_through(sample_turn)
    return stored_turns, stored_turns[prior_turn], stored_turns[prior_turn - 1]


def first_turn_from(sample_turn):
    """``sample_turn`` as host-processed turn 1."""
    return host_processed_turn_as(sample_turn, 1)


def first_reliable_turn_from(sample_turn):
    """``sample_turn`` as its accelerated game's first reliable scoreboard turn N."""
    first_reliable_turn = sample_turn.settings.acceleratedturns
    assert first_reliable_turn > 1
    return host_processed_turn_as(sample_turn, first_reliable_turn)


def prior_turn_ensure_context(
    sample_turn,
    persistence: InferenceRowPersistenceService,
    *,
    prior_turn: int = 110,
    game_id: int = GAME_ID,
    scheduler: InferenceRowScheduler | None = None,
):
    from api_test_support.export_chain_test_fixtures import (
        export_chain_query_context,
        seed_fleet_unwind_through,
    )

    stored_turns, _, _ = prior_turn_chain(sample_turn, prior_turn=prior_turn)
    player_id = inference_target_player_id(sample_turn)

    def load_turn(turn_number: int):
        return stored_turns.get(turn_number)

    ctx = export_chain_query_context(
        sample_turn,
        persistence=persistence,
        scheduler=scheduler,
        stored_turns=stored_turns,
    )
    seed_fleet_unwind_through(ctx, through_turn=prior_turn, player_id=player_id)
    scope = ExportScope(
        game_id=game_id,
        perspective=perspective(sample_turn),
        turn=prior_turn,
        player_id=player_id,
    )
    return ctx, scope, player_id, stored_turns, load_turn


def ship_build_wire(
    *,
    combo_id: str,
    label: str,
    hull_id: int,
    engine_id: int = 1,
    count: int = 1,
) -> dict[str, object]:
    return {
        "comboId": combo_id,
        "label": label,
        "count": count,
        "hullId": hull_id,
        "engineId": engine_id,
        "beamId": None,
        "torpId": None,
        "beamCount": 0,
        "launcherCount": 0,
    }


def ship_build_domain(
    *,
    combo_id: str,
    label: str,
    hull_id: int,
    engine_id: int = 1,
    count: int = 1,
) -> InferenceSolutionShipBuild:
    return InferenceSolutionShipBuild(
        combo_id=combo_id,
        label=label,
        count=count,
        hull_id=hull_id,
        engine_id=engine_id,
        beam_id=None,
        torp_id=None,
        beam_count=0,
        launcher_count=0,
    )


def inference_solution(
    *,
    objective_value: int,
    actions: tuple[InferenceSolutionAction, ...] = (),
    ship_builds: tuple[InferenceSolutionShipBuild, ...] = (),
) -> InferenceSolution:
    return InferenceSolution(
        objective_value=objective_value,
        actions=actions,
        ship_builds=ship_builds,
    )


def live_ladder_state(
    policy_steps: tuple[InferenceTierPolicyStep, ...], **ladder_fields: object
) -> PolicyLadderState:
    """A ladder a live run can search: these unscaled steps, run on the default level."""
    search_effort, scaled_steps = search_effort_limits_with_scaled_steps(
        DEFAULT_SEARCH_EFFORT_LEVEL, policy_steps
    )
    return PolicyLadderState(
        policy_steps=scaled_steps,
        search_effort=search_effort,
        **ladder_fields,
    )


def schedule_row_with_ladder(
    scheduler: InferenceRowScheduler,
    sample_turn,
    player_id: int,
    *,
    merged_solutions: list[InferenceSolution],
    last_status: str | None = None,
    time_limited: bool = False,
    ladder_complete: bool = False,
    game_id: int = GAME_ID,
    scores_epoch: int | None = FRESH_SCORES_EPOCH,
    stored_turns: dict[int, TurnInfo] | None = None,
) -> InferenceStreamScope:
    """Schedule a row whose live ladder has this state and solves the turn the row shows.

    An accelerated backfill row plans from its first reliable turn, so it needs ``stored_turns``.
    """
    score = next(row for row in sample_turn.scores if row.ownerid == player_id)
    schedule_connect_row(
        scheduler,
        score=score,
        turn=sample_turn,
        player_id=player_id,
        game_id=game_id,
        perspective=perspective(sample_turn),
        query_context=scores_query_context(
            sample_turn, scheduler=scheduler, stored_turns=stored_turns
        ),
        load_scoreboard_turn=None if stored_turns is None else stored_turns.get,
    )
    stream_scope = stream_scope_for_turn(sample_turn, game_id=game_id)
    run = scheduler.row_run_for_player(stream_scope, player_id)
    assert run is not None
    orchestration = run.ladder.orchestration
    if orchestration is not None:
        orchestration.current_segment_index = orchestration.segments.index(
            orchestration.path.row_segment
        )
    run.ladder = replace(
        run.ladder,
        ladder_state=live_ladder_state(
            (),
            merged_solutions=merged_solutions,
            last_status=last_status,
            time_limited=time_limited,
            ladder_complete=ladder_complete,
        ),
        scores_epoch=scores_epoch,
    )
    return stream_scope


def cached_inference_row(summary: str = "cached") -> PersistedInferenceRow:
    """A complete exact scores row with no solutions, as a stored row in tests."""
    return PersistedInferenceRow(
        status=STATUS_EXACT,
        summary=summary,
        solution_count=0,
        is_complete=True,
        solutions=[],
    )


def put_persisted_row(
    persistence: InferenceRowPersistenceService,
    sample_turn,
    player_id: int,
    row: PersistedInferenceRow,
    *,
    game_id: int = GAME_ID,
    host_turn: int | None = None,
    perspective_id: int | None = None,
) -> None:
    """Persist a scores inference row for tests.

    ``perspective_id`` defaults to ``sample_turn.player.id``. When the game
    perspective under test differs (e.g. fleet streams hard-code perspective 1
    while the sample turn's logged-in player is another id), pass it explicitly.
    """
    persistence.put_row_without_notify(
        game_id,
        perspective_id if perspective_id is not None else perspective(sample_turn),
        host_turn if host_turn is not None else sample_turn.settings.turn,
        player_id,
        row,
    )


def scores_missing_step(probe, *, turn: int, player_id: int):
    """Return the scores missing ensure step; fleet prerequisites must already be seeded."""
    fleet_steps = [step for step in probe.missing_steps if step.analytic_id == "fleet"]
    assert not fleet_steps, (
        "probe reports missing fleet steps; seed fleet prerequisites before asserting "
        f"scores-only missing work: {fleet_steps}"
    )
    return ensure_missing_step(probe, analytic_id="scores", turn=turn, player_id=player_id)


def ensure_missing_step(
    probe,
    *,
    analytic_id: str,
    turn: int,
    player_id: int | None,
):
    """Return the single missing ensure step for analytic/turn/player."""
    matches = [
        step
        for step in probe.missing_steps
        if step.analytic_id == analytic_id and step.turn == turn and step.player_id == player_id
    ]
    assert len(matches) == 1
    return matches[0]


def materialize_scores_tree(ctx, player_id: int, *, turn: int | None = None):
    scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=turn if turn is not None else ctx.ambient_turn,
        player_id=player_id,
    )
    return EXPORT_CATALOG.materialize_export_tree(ctx, scope), scope


def hull_catalog_mask_branch(turn, player_id: int, override) -> dict[str, list[int]]:
    """The export's ``hullCatalogMask`` branch for ``player_id`` under ``override``."""
    resolved = resolve_hull_catalog_mask(turn, player_id, user_enabled_hull_ids=override)
    return {"enabledHullIds": sorted(resolved.effective_enabled_hull_ids)}


def override_unlike_the_default_mask(turn, player_id: int) -> frozenset[int]:
    """An override whose effective mask differs from the player's default mask."""
    default = resolve_hull_catalog_mask(turn, player_id, user_enabled_hull_ids=None)
    override = frozenset({min(default.effective_enabled_hull_ids)})
    assert hull_catalog_mask_branch(turn, player_id, override) != hull_catalog_mask_branch(
        turn, player_id, None
    )
    return override
