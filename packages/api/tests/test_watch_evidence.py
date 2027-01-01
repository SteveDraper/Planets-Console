"""Each analytic's persistence policy watches the evidence it supplies to a root's plan."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.export_context import (
    AnalyticQueryContext,
    backfill_earlier_turns_disabled,
    make_analytic_query_context,
)
from api.analytics.fleet.compute_orchestration import FLEET_PERSISTENCE_POLICY
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.homeworld_locator.compute_orchestration import HOMEWORLD_PERSISTENCE_POLICY
from api.analytics.homeworld_locator.compute_services import build_ephemeral_homeworld_services
from api.analytics.homeworld_locator.constants import ANALYTIC_ID as HOMEWORLD_ANALYTIC_ID
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores.compute_orchestration import SCORES_PERSISTENCE_POLICY
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.analytics.visibility.compute_orchestration import VISIBILITY_PERSISTENCE_POLICY
from api.analytics.visibility.compute_services import VisibilityComputeServices
from api.analytics.visibility.constants import ANALYTIC_ID as VISIBILITY_ANALYTIC_ID
from api.analytics.visibility.constants import HISTORY_ANALYTIC_ID as VISIBILITY_HISTORY_ANALYTIC_ID
from api.analytics.visibility.history_orchestration import VISIBILITY_HISTORY_PERSISTENCE_POLICY
from api.analytics.visibility.persistence import VisibilityPersistenceService
from api.compute.persistence import PersistencePolicy
from api.compute.scope import WILDCARD, ComputeScope
from api.evidence_losses import EvidenceKey, EvidenceLosses
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import (
    export_chain_query_context,
    fixed_turn_settings,
    memory_fleet_persistence,
)

from tests.scores_exports_helpers import scores_query_context

GAME_ID = 628580
PERSPECTIVE = 1
PLAYER_ID = 8
OTHER_PLAYER_ID = 9
FIRST_RELIABLE_TURN = 5


def _scope(analytic_id: str, turn: int, player_id: int | str = PLAYER_ID) -> ComputeScope:
    return ComputeScope(
        analytic_id=analytic_id,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        turn=turn,
        player_id=player_id,
    )


def _context(sample_turn, export_services: dict[str, object]) -> AnalyticQueryContext:
    return make_analytic_query_context(
        sample_turn,
        TurnAnalyticsOptions(),
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        export_services=export_services,
        read_backfill_earlier_turns=backfill_earlier_turns_disabled,
    )


def _sees_loss(
    policy: PersistencePolicy,
    ctx: AnalyticQueryContext,
    scope: ComputeScope,
    losses: EvidenceLosses,
    key: EvidenceKey,
) -> bool:
    """Whether a watch started for ``scope`` sees a loss of ``key``."""
    watch = policy.watch_evidence(ctx, scope)
    assert not watch.has_losses
    losses.record(key)
    return watch.has_losses


def _accelerated_turn(sample_turn, turn_number: int):
    return replace(
        sample_turn,
        settings=replace(
            sample_turn.settings, turn=turn_number, acceleratedturns=FIRST_RELIABLE_TURN
        ),
    )


@pytest.mark.parametrize("root_analytic_id", [FLEET_ANALYTIC_ID, SCORES_ANALYTIC_ID])
def test_fleet_watches_the_root_players_evidence(sample_turn, root_analytic_id):
    ctx = export_chain_query_context(sample_turn)
    losses = ctx.export_services[FLEET_ANALYTIC_ID].persistence.evidence_losses
    scope = _scope(root_analytic_id, 111)

    def sees(*key: int) -> bool:
        return _sees_loss(FLEET_PERSISTENCE_POLICY, ctx, scope, losses, key)

    assert sees(GAME_ID, PERSPECTIVE, PLAYER_ID)
    assert not sees(GAME_ID, PERSPECTIVE, OTHER_PLAYER_ID)
    assert not sees(GAME_ID, PERSPECTIVE + 1, PLAYER_ID)


def test_scores_watches_only_the_roots_own_row_on_a_reliable_turn(sample_turn):
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    turn = _accelerated_turn(sample_turn, FIRST_RELIABLE_TURN + 2)
    ctx = scores_query_context(turn, persistence=rows)
    scope = _scope(SCORES_ANALYTIC_ID, turn.settings.turn)

    def sees(*key: int) -> bool:
        return _sees_loss(SCORES_PERSISTENCE_POLICY, ctx, scope, rows.evidence_losses, key)

    assert sees(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN + 2, PLAYER_ID)
    assert not sees(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN + 2, OTHER_PLAYER_ID)
    assert not sees(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN + 1, PLAYER_ID)
    assert not sees(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID)


def test_scores_also_watches_the_first_reliable_row_on_a_turn_filled_from_it(sample_turn):
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    turn = _accelerated_turn(sample_turn, FIRST_RELIABLE_TURN - 2)
    ctx = scores_query_context(turn, persistence=rows)
    scope = _scope(SCORES_ANALYTIC_ID, turn.settings.turn)

    def sees(*key: int) -> bool:
        return _sees_loss(SCORES_PERSISTENCE_POLICY, ctx, scope, rows.evidence_losses, key)

    assert sees(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN - 2, PLAYER_ID)
    assert sees(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID)
    assert not sees(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, OTHER_PLAYER_ID)
    assert not sees(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN - 1, PLAYER_ID)


def test_scores_watches_the_roots_own_row_when_no_turn_is_stored(sample_turn):
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    ctx = scores_query_context(sample_turn, persistence=rows, stored_turns={})
    scope = _scope(SCORES_ANALYTIC_ID, 111)

    assert _sees_loss(
        SCORES_PERSISTENCE_POLICY,
        ctx,
        scope,
        rows.evidence_losses,
        (GAME_ID, PERSPECTIVE, 111, PLAYER_ID),
    )


def test_homeworld_watches_the_game_state_and_the_roots_perspective(sample_turn):
    homeworld = HomeworldLocatorPersistenceService(MemoryAssetBackend(initial={}))
    turns = {sample_turn.settings.turn: sample_turn}
    services = build_ephemeral_homeworld_services(
        persistence=homeworld,
        fleet_persistence=memory_fleet_persistence(),
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        load_turn=turns.get,
        turn_settings=fixed_turn_settings(sample_turn.settings),
    )
    ctx = _context(sample_turn, {HOMEWORLD_ANALYTIC_ID: services})
    scope = _scope(HOMEWORLD_ANALYTIC_ID, sample_turn.settings.turn, WILDCARD)

    def sees(*key: int) -> bool:
        return _sees_loss(HOMEWORLD_PERSISTENCE_POLICY, ctx, scope, homeworld.evidence_losses, key)

    assert sees(GAME_ID)
    assert sees(GAME_ID, PERSPECTIVE)
    assert not sees(GAME_ID, PERSPECTIVE + 1)
    assert not sees(GAME_ID + 1)


@pytest.mark.parametrize(
    ("policy", "analytic_id"),
    [
        (VISIBILITY_PERSISTENCE_POLICY, VISIBILITY_ANALYTIC_ID),
        (VISIBILITY_HISTORY_PERSISTENCE_POLICY, VISIBILITY_HISTORY_ANALYTIC_ID),
    ],
)
def test_visibility_watches_the_roots_perspective(sample_turn, policy, analytic_id):
    visibility = VisibilityPersistenceService(MemoryAssetBackend(initial={}))
    ctx = _context(sample_turn, {VISIBILITY_ANALYTIC_ID: VisibilityComputeServices(visibility)})
    scope = _scope(analytic_id, sample_turn.settings.turn, WILDCARD)

    def sees(*key: int) -> bool:
        return _sees_loss(policy, ctx, scope, visibility.evidence_losses, key)

    assert sees(GAME_ID, PERSPECTIVE)
    assert not sees(GAME_ID, PERSPECTIVE + 1)
    assert not sees(GAME_ID + 1, PERSPECTIVE)


@pytest.mark.parametrize(
    ("policy", "scope"),
    [
        pytest.param(FLEET_PERSISTENCE_POLICY, _scope(FLEET_ANALYTIC_ID, 111), id="fleet"),
        pytest.param(SCORES_PERSISTENCE_POLICY, _scope(SCORES_ANALYTIC_ID, 111), id="scores"),
        pytest.param(
            HOMEWORLD_PERSISTENCE_POLICY,
            _scope(HOMEWORLD_ANALYTIC_ID, 111, WILDCARD),
            id="homeworld",
        ),
        pytest.param(
            VISIBILITY_PERSISTENCE_POLICY,
            _scope(VISIBILITY_ANALYTIC_ID, 111, WILDCARD),
            id="visibility",
        ),
        pytest.param(
            VISIBILITY_HISTORY_PERSISTENCE_POLICY,
            _scope(VISIBILITY_HISTORY_ANALYTIC_ID, 111, WILDCARD),
            id="visibility-history",
        ),
    ],
)
def test_a_context_without_the_services_gives_an_empty_watch(sample_turn, policy, scope):
    assert policy.watch_evidence(_context(sample_turn, {}), scope).keys == ()


def test_a_scores_bundle_without_row_persistence_gives_an_empty_watch(sample_turn):
    ctx = scores_query_context(sample_turn, persistence=None)

    watch = SCORES_PERSISTENCE_POLICY.watch_evidence(ctx, _scope(SCORES_ANALYTIC_ID, 111))

    assert watch.keys == ()
