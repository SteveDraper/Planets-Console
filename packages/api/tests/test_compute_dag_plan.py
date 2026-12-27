"""The nodes and dependency edges a DAG plan holds, over fixture and production catalogs."""

from __future__ import annotations

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute import build_compute_registry
from api.compute.dag import PlannedComputeNode

from tests.compute_dag_test_helpers import walk_and_plan
from tests.compute_orchestrator_fixtures import inline_compute_registration, make_export_scope
from tests.fixtures.export_framework.chain_exports import CHAIN_ID
from tests.fixtures.export_framework.diamond_exports import (
    BRANCH_B_ID,
    BRANCH_C_ID,
    ROOT_ID,
    SHARED_ID,
)
from tests.fixtures.export_framework.harness import (
    CHAIN_FIXTURE_EXPORT_REGISTRY,
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    build_stored_turn_chain,
    make_fixture_query_context,
)
from tests.fixtures.export_framework.state import FIXTURE_EXPORT_STATE
from tests.off_mode_catch_up_helpers import (
    FLEET_SCORES_REGISTRY,
    context_at_turn,
    store_generation,
    write_evidence_mark,
)
from tests.scores_exports_helpers import first_player_id

type NodeKey = tuple[str, int]


def _edges_in_plan_order(
    planned: tuple[PlannedComputeNode, ...],
) -> list[tuple[NodeKey, list[NodeKey]]]:
    """Each planned node with its dependency nodes, as (analytic id, turn) keys."""
    return [
        (
            (node.scope.analytic_id, node.scope.turn),
            [(scope.analytic_id, scope.turn) for scope in node.dependency_scopes],
        )
        for node in planned
    ]


def test_a_diamond_is_planned_leaves_first_with_the_shared_node_once(sample_turn):
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    turn = sample_turn.settings.turn

    planned = walk_and_plan(
        ctx,
        ROOT_ID,
        make_export_scope(sample_turn),
        compute_registry=build_compute_registry(
            inline_compute_registration(analytic_id)
            for analytic_id in (ROOT_ID, BRANCH_B_ID, BRANCH_C_ID, SHARED_ID)
        ),
    )

    assert _edges_in_plan_order(planned) == [
        ((SHARED_ID, turn), []),
        ((BRANCH_B_ID, turn), [(SHARED_ID, turn)]),
        ((BRANCH_C_ID, turn), [(SHARED_ID, turn)]),
        ((ROOT_ID, turn), [(BRANCH_B_ID, turn), (BRANCH_C_ID, turn)]),
    ]


@pytest.mark.parametrize(
    ("persisted_turns", "expected"),
    [
        (
            (),
            [
                ((CHAIN_ID, 1), []),
                ((CHAIN_ID, 2), [(CHAIN_ID, 1)]),
                ((CHAIN_ID, 3), [(CHAIN_ID, 2)]),
                ((CHAIN_ID, 4), [(CHAIN_ID, 3)]),
            ],
        ),
        ((2,), [((CHAIN_ID, 3), []), ((CHAIN_ID, 4), [(CHAIN_ID, 3)])]),
    ],
    ids=["whole-chain", "ends-above-a-satisfied-turn"],
)
def test_a_turn_chain_has_an_edge_to_each_planned_prior_turn(
    sample_turn, persisted_turns, expected
):
    turns = build_stored_turn_chain(sample_turn, through_turn=4)
    ctx = make_fixture_query_context(
        turns[4], stored_turns=turns, registry=CHAIN_FIXTURE_EXPORT_REGISTRY
    )
    for turn in persisted_turns:
        FIXTURE_EXPORT_STATE.mark_persisted(CHAIN_ID, make_export_scope(turns[turn]))

    planned = walk_and_plan(
        ctx,
        CHAIN_ID,
        make_export_scope(turns[4]),
        compute_registry=build_compute_registry((inline_compute_registration(CHAIN_ID),)),
    )

    assert _edges_in_plan_order(planned) == expected


@pytest.mark.parametrize("root_analytic_id", [FLEET_ANALYTIC_ID, SCORES_ANALYTIC_ID])
def test_an_off_walk_root_has_an_edge_to_the_fleet_turn_behind_the_mark(
    sample_turn, root_analytic_id
):
    """With Backfill off only fleet@39 is redone: it is behind the mark, and fleet@38 is not."""
    host, ctx = context_at_turn(sample_turn, 40)
    player_id = first_player_id(host)
    persistence = ctx.export_services[FLEET_ANALYTIC_ID].persistence
    identity = (ctx.game_id, ctx.perspective)
    write_evidence_mark(persistence, *identity, player_id, generation=2, applies_from=38)
    store_generation(persistence, *identity, 38, player_id, 2, ship_id=38)
    store_generation(persistence, *identity, 39, player_id, 1, ship_id=39)

    planned = walk_and_plan(
        ctx,
        root_analytic_id,
        ExportScope(
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            turn=40,
            player_id=player_id,
        ),
        compute_registry=FLEET_SCORES_REGISTRY,
        force_root=True,
    )

    assert _edges_in_plan_order(planned) == [
        ((FLEET_ANALYTIC_ID, 39), []),
        ((root_analytic_id, 40), [(FLEET_ANALYTIC_ID, 39)]),
    ]
