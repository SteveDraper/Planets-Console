"""F7.3: fleet export ensure/probe provenance gates and compute short-circuit."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

from api.analytics.export_dependency_walk import walk_dependency_tree
from api.analytics.export_types import ExportScope
from api.analytics.fleet.chain import (
    _is_fleet_snapshot_cache_hit,
    _materialize_and_persist_player_turn,
    get_or_materialize_fleet_snapshot,
)
from api.analytics.fleet.exports import EXPORT_CATALOG
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetMaterializationProvenance,
    PersistedFleetLedger,
)
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.turn_roster import iter_turn_players
from api.serialization.inference_row_persistence import PersistedInferenceRow

from tests.export_chain_test_fixtures import (
    GAME_ID,
    enable_backfill_earlier_turns,
    export_chain_query_context,
)
from tests.fleet_exports_helpers import materialize_fleet_tree
from tests.scope_node_views_helpers import PROCESS_SCOPE_NODE_VIEWS
from tests.scores_exports_helpers import (
    ensure_missing_step,
    first_player_id,
    perspective,
    put_persisted_row,
)


def _partial_persisted_ledger(player_id: int) -> PersistedFleetLedger:
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=player_id),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=False,
        ),
    )


def _turn_chain_through(sample_turn, *, through_turn: int):
    chain = {}
    for turn_number in range(1, through_turn + 1):
        chain[turn_number] = replace(
            sample_turn,
            settings=replace(sample_turn.settings, turn=turn_number),
            game=replace(sample_turn.game, turn=turn_number),
        )
    return chain


def test_partial_fleet_ledger_is_not_ensure_satisfied(sample_turn, persistence):
    player_id = first_player_id(sample_turn)
    turn_number = 8
    stored_turns = _turn_chain_through(sample_turn, through_turn=turn_number)
    ctx = export_chain_query_context(
        sample_turn,
        persistence=persistence,
        stored_turns=stored_turns,
    )
    fleet_services = ctx.export_services["fleet"]
    fleet_services.persistence.put_ledger(
        GAME_ID,
        perspective(sample_turn),
        turn_number,
        player_id,
        _partial_persisted_ledger(player_id),
    )

    scope = ExportScope(
        game_id=GAME_ID,
        perspective=perspective(sample_turn),
        turn=turn_number,
        player_id=player_id,
    )

    assert EXPORT_CATALOG.is_persisted(ctx, scope) is False
    assert EXPORT_CATALOG.is_ensure_satisfied is not None
    assert EXPORT_CATALOG.is_ensure_satisfied(ctx, scope) is False


def test_non_final_ledger_satisfies_observation_but_not_final_quality(
    sample_turn,
    persistence,
):
    from api.analytics.export_dependency_walk import is_ensure_dependency_satisfied
    from api.analytics.export_types import EnsureDependency
    from api.analytics.fleet.exports import is_fleet_export_observation_satisfied

    player_id = first_player_id(sample_turn)
    turn_number = 8
    stored_turns = _turn_chain_through(sample_turn, through_turn=turn_number)
    ctx = export_chain_query_context(
        sample_turn,
        persistence=persistence,
        stored_turns=stored_turns,
    )
    fleet_services = ctx.export_services["fleet"]
    fleet_services.persistence.put_ledger(
        GAME_ID,
        perspective(sample_turn),
        turn_number,
        player_id,
        _partial_persisted_ledger(player_id),
    )
    scope = ExportScope(
        game_id=GAME_ID,
        perspective=perspective(sample_turn),
        turn=turn_number,
        player_id=player_id,
    )
    assert is_fleet_export_observation_satisfied(ctx, scope) is True
    assert EXPORT_CATALOG.is_ensure_satisfied(ctx, scope) is False
    assert (
        is_ensure_dependency_satisfied(
            ctx,
            EnsureDependency(analytic_id="fleet", quality="observation"),
            scope,
        )
        is True
    )
    assert (
        is_ensure_dependency_satisfied(
            ctx,
            EnsureDependency(analytic_id="fleet", quality="final"),
            scope,
        )
        is False
    )


def test_probe_fleet_at_8_lists_missing_scores_5_6_7_with_partial_ledgers(
    sample_turn,
    persistence,
):
    """628580-style gap: partial fleet@8 with no scores rows for turns 5-7."""
    player_id = first_player_id(sample_turn)
    turn_number = 8
    stored_turns = _turn_chain_through(sample_turn, through_turn=turn_number)
    ctx = export_chain_query_context(
        sample_turn,
        persistence=persistence,
        stored_turns=stored_turns,
    )
    enable_backfill_earlier_turns(ctx)
    fleet_services = ctx.export_services["fleet"]
    fleet_services.persistence.put_ledger(
        GAME_ID,
        perspective(sample_turn),
        turn_number,
        player_id,
        _partial_persisted_ledger(player_id),
    )
    put_persisted_row(
        persistence,
        stored_turns[3],
        player_id,
        PersistedInferenceRow(
            status=STATUS_EXACT,
            summary="seed",
            solution_count=0,
            is_complete=True,
            solutions=[],
        ),
    )

    probe = ctx.probe("fleet", {"turn": turn_number, "player_id": player_id})
    assert probe.status == "ok"

    missing_fleet_turns = sorted(
        step.turn
        for step in probe.missing_steps
        if step.analytic_id == "fleet" and step.player_id == player_id
    )
    assert {5, 6, 7}.issubset(missing_fleet_turns)
    assert not any(step.analytic_id == "scores" for step in probe.missing_steps)

    walk = walk_dependency_tree(
        ctx,
        "fleet",
        ExportScope(
            game_id=GAME_ID,
            perspective=perspective(sample_turn),
            turn=turn_number,
            player_id=player_id,
        ),
        visiting=set(),
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )
    walk_fleet_turns = sorted(
        step.turn
        for step in walk.missing_steps
        if step.analytic_id == "fleet" and step.player_id == player_id
    )
    assert {5, 6, 7}.issubset(walk_fleet_turns)
    assert not any(step.analytic_id == "scores" for step in walk.missing_steps)
    fleet_step = ensure_missing_step(
        probe,
        analytic_id="fleet",
        turn=turn_number,
        player_id=player_id,
    )
    assert fleet_step.status == "not_persisted"


def test_get_or_materialize_fleet_snapshot_does_not_short_circuit_on_partial_cache(
    sample_turn,
    persistence,
):
    player_id = first_player_id(sample_turn)
    turn_number = 8
    stored_turns = _turn_chain_through(sample_turn, through_turn=turn_number)
    turn = stored_turns[turn_number]
    host_turn = replace(
        sample_turn,
        settings=replace(sample_turn.settings, turn=turn_number),
        game=replace(sample_turn.game, turn=turn_number),
    )
    ctx = export_chain_query_context(
        host_turn,
        persistence=persistence,
        stored_turns=stored_turns,
        seed_fleet_prerequisites_for=tuple(player.id for player in iter_turn_players(turn)),
    )
    fleet_services = ctx.export_services["fleet"]
    fleet_services.persistence.put_ledger(
        GAME_ID,
        perspective(sample_turn),
        turn_number,
        player_id,
        _partial_persisted_ledger(player_id),
    )

    perspective_id = perspective(sample_turn)
    roster_ids = {player.id for player in iter_turn_players(turn)}
    cached_snapshot = fleet_services.persistence.get_snapshot(
        GAME_ID,
        perspective_id,
        turn_number,
    )
    assert (
        _is_fleet_snapshot_cache_hit(
            fleet_services.persistence,
            GAME_ID,
            perspective_id,
            turn_number,
            turn,
            cached_snapshot,
        )
        is False
    )

    snapshot = get_or_materialize_fleet_snapshot(
        fleet_services.persistence,
        GAME_ID,
        perspective_id,
        turn,
        load_turn=ctx.load_turn,
        inference_materialization=fleet_services.inference_materialization,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )

    assert snapshot is not None
    assert roster_ids <= {ledger.player_id for ledger in snapshot.players}
    rematerialized = fleet_services.persistence.get_ledger(
        GAME_ID,
        perspective_id,
        turn_number,
        player_id,
    )
    assert rematerialized is not None
    # Planted partial had prior_ledger_at_n_minus_1=False; rematerialize must replace it.
    assert rematerialized.provenance.prior_ledger_at_n_minus_1 is True


def test_get_or_materialize_fleet_ledger_rematerializes_when_cached_partial(
    sample_turn,
    persistence,
):
    player_id = first_player_id(sample_turn)
    turn_number = 8
    stored_turns = _turn_chain_through(sample_turn, through_turn=turn_number)
    turn = stored_turns[turn_number]
    roster_player_ids = tuple(player.id for player in iter_turn_players(turn))
    host_turn = replace(
        sample_turn,
        settings=replace(sample_turn.settings, turn=turn_number),
        game=replace(sample_turn.game, turn=turn_number),
    )
    ctx = export_chain_query_context(
        host_turn,
        persistence=persistence,
        stored_turns=stored_turns,
        seed_fleet_prerequisites_for=roster_player_ids,
    )
    fleet_services = ctx.export_services["fleet"]
    # Terminal scores@N so provenance can close honestly on rematerialize.
    for host_turn_number in range(2, turn_number + 1):
        for row_player_id in roster_player_ids:
            put_persisted_row(
                persistence,
                stored_turns[host_turn_number],
                row_player_id,
                PersistedInferenceRow(
                    status=STATUS_EXACT,
                    summary="seed",
                    solution_count=0,
                    is_complete=True,
                    solutions=[],
                ),
                host_turn=host_turn_number,
            )
    fleet_services.persistence.put_ledger(
        GAME_ID,
        perspective(sample_turn),
        turn_number,
        player_id,
        _partial_persisted_ledger(player_id),
    )

    materialize_calls = 0
    original = _materialize_and_persist_player_turn

    def counting_materialize(*args, **kwargs):
        nonlocal materialize_calls
        materialize_calls += 1
        return original(*args, **kwargs)

    with patch(
        "api.analytics.fleet.chain._materialize_and_persist_player_turn",
        side_effect=counting_materialize,
    ):
        get_or_materialize_fleet_snapshot(
            fleet_services.persistence,
            GAME_ID,
            perspective(sample_turn),
            turn,
            load_turn=ctx.load_turn,
            inference_materialization=fleet_services.inference_materialization,
            scope_views=PROCESS_SCOPE_NODE_VIEWS,
        )

    assert materialize_calls >= 1
    loaded = fleet_services.persistence.get_ledger(
        GAME_ID,
        perspective(sample_turn),
        turn_number,
        player_id,
    )
    assert loaded is not None
    assert loaded.provenance.is_final is True


def test_ensure_fleet_export_succeeds_when_provenance_final(sample_turn, persistence):
    player_id = first_player_id(sample_turn)
    turn_number = 8
    stored_turns = _turn_chain_through(sample_turn, through_turn=turn_number)
    host_turn = stored_turns[turn_number]
    ctx = export_chain_query_context(
        host_turn,
        persistence=persistence,
        stored_turns=stored_turns,
        seed_fleet_prerequisites_for=player_id,
    )
    put_persisted_row(
        persistence,
        host_turn,
        player_id,
        PersistedInferenceRow(
            status=STATUS_EXACT,
            summary="seed",
            solution_count=0,
            is_complete=True,
            solutions=[],
        ),
    )
    scope = ExportScope(
        game_id=GAME_ID,
        perspective=perspective(sample_turn),
        turn=turn_number,
        player_id=player_id,
    )

    assert EXPORT_CATALOG.ensure_export(ctx, scope) is True
    assert EXPORT_CATALOG.is_ensure_satisfied(ctx, scope) is True

    tree, _ = materialize_fleet_tree(ctx, player_id)
    assert tree["meta"]["hostTurn"] == turn_number
