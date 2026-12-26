"""Eliminated players persist an empty final fleet ledger (#528)."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import pytest
from api.analytics.export_dependency_walk import walk_dependency_tree
from api.analytics.export_types import ExportScope
from api.analytics.fleet.compute_orchestration import (
    FleetPersistencePolicy,
    build_fleet_materialization_leg_job_wire,
)
from api.analytics.fleet.compute_plane.observation_leg import run_fleet_observation_leg
from api.analytics.fleet.eliminated_player import player_has_on_walk_root
from api.analytics.fleet.fleet_table_player_run import wire_materialized_complete_event
from api.analytics.fleet.serialization import (
    persisted_fleet_ledger_from_json,
    persisted_fleet_ledger_to_json,
)
from api.analytics.fleet.types import FleetAcquisitionLedger, FleetShipRecord, PersistedFleetLedger
from api.analytics.off_mode_prior_dependency import (
    OFF_MODE_PRIOR_FLEET,
    off_mode_ensure_dependencies,
)
from api.compute.dag import plan_compute_dag
from api.compute.registry import COMPUTE_REGISTRY
from api.compute.scope import ComputeScope
from api.compute.wire import DependencyOutputs
from api.errors import FleetScoresEvidenceOpenError
from api_test_support.export_chain_test_fixtures import (
    GAME_ID,
    PROCESS_SCOPE_NODE_VIEWS,
    enable_backfill_earlier_turns,
    export_chain_query_context,
)
from api_test_support.fleet_compute_services_helpers import fleet_turn_reads_over

from tests.scores_exports_helpers import first_player_id, perspective
from tests.submission_open_helpers import explicit_submission_open

_FLEET = "fleet"


def _stamp_player(
    sample_turn,
    player_id: int,
    *,
    status: int,
    statusturn: int,
    turn_number: int,
    username: str | None = None,
):
    def stamp(player):
        if player.id != player_id:
            return player
        updates: dict[str, object] = {"status": status, "statusturn": statusturn}
        if username is not None:
            updates["username"] = username
        return replace(player, **updates)

    return replace(
        sample_turn,
        settings=replace(sample_turn.settings, turn=turn_number),
        game=replace(sample_turn.game, turn=turn_number),
        player=stamp(sample_turn.player),
        players=[stamp(player) for player in sample_turn.players],
    )


def _scope(turn, player_id: int) -> ExportScope:
    return ExportScope(
        game_id=GAME_ID,
        perspective=perspective(turn),
        turn=turn.settings.turn,
        player_id=player_id,
    )


def _ship_ledger(player_id: int) -> PersistedFleetLedger:
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(
            player_id=player_id,
            player_name="filled",
            records=[FleetShipRecord(record_id="should-drop")],
        ),
    )


@pytest.mark.parametrize(
    ("turn_number", "statusturn"),
    [(24, 24), (27, 24)],
)
def test_eliminated_player_empty_final_ledger_without_prior_or_scores(
    sample_turn,
    persistence,
    turn_number: int,
    statusturn: int,
):
    player_id = first_player_id(sample_turn)
    turn = _stamp_player(
        sample_turn,
        player_id,
        status=3,
        statusturn=statusturn,
        turn_number=turn_number,
        username="dead",
    )
    ctx = export_chain_query_context(
        turn,
        persistence=persistence,
        stored_turns={turn_number: turn},
    )
    scope = _scope(turn, player_id)
    walk = walk_dependency_tree(
        ctx,
        _FLEET,
        scope,
        visiting=set(),
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )
    assert walk.turn_unavailable is None
    pending_turns = [
        (analytic_id, pending.turn) for analytic_id, pending, _catalog in walk.pending_ensure
    ]
    assert pending_turns == [(_FLEET, turn_number)]

    planned = plan_compute_dag(
        ctx,
        _FLEET,
        scope,
        compute_registry=COMPUTE_REGISTRY,
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )
    assert len(planned) == 1
    assert planned[0].dependency_scopes == ()

    fleet_services = ctx.export_services[_FLEET]
    with (
        patch.object(
            fleet_services.persistence,
            "get_ledger",
            side_effect=AssertionError("eliminated fleet must not load a prior ledger"),
        ),
        patch(
            "api.analytics.fleet.chain.ensure_fleet_baseline_for_player",
            side_effect=AssertionError("eliminated fleet must not load a baseline"),
        ),
    ):
        job_wire = build_fleet_materialization_leg_job_wire(
            ComputeScope(
                analytic_id=_FLEET,
                game_id=GAME_ID,
                perspective=perspective(turn),
                turn=turn_number,
                player_id=player_id,
            ),
            dependency_outputs=DependencyOutputs(),
            ctx=ctx,
            submission_open=explicit_submission_open(),
        )
    assert "priorLedgerWire" not in job_wire
    assert "baselineLedgerWire" not in job_wire
    assert job_wire["eliminatedAtTurn"] is True
    assert "emptyLedgerWire" not in job_wire
    assert "provenanceWire" not in job_wire
    assert "turnWire" not in job_wire

    observed = run_fleet_observation_leg(job_wire)
    assert observed.payload is not None
    assert "persistedLedgerWire" not in observed.payload
    assert observed.payload["eliminatedAtTurn"] is True
    assert observed.payload["fleetPersistLeg"] == "observation"

    compute_scope = ComputeScope(
        analytic_id=_FLEET,
        game_id=GAME_ID,
        perspective=perspective(turn),
        turn=turn_number,
        player_id=player_id,
    )
    ledger_persisted_events: list[tuple[int, int]] = []
    fleet_services.persistence.on_ledger_persisted = lambda event: ledger_persisted_events.append(
        (event.fleet_turn, event.player_id)
    )
    mark_before_observation = fleet_services.persistence.evidence_mark(
        GAME_ID,
        perspective(turn),
        player_id,
    )

    observation_wire = dict(observed.payload)
    observation_deferred = FleetPersistencePolicy().persist(ctx, compute_scope, observation_wire)
    assert observation_deferred is None
    assert ledger_persisted_events == []
    assert (
        fleet_services.persistence.has_final_ledger(
            GAME_ID,
            perspective(turn),
            turn_number,
            player_id,
        )
        is False
    )
    after_observation = fleet_services.persistence.get_ledger(
        GAME_ID,
        perspective(turn),
        turn_number,
        player_id,
    )
    assert after_observation is not None
    assert after_observation.ledger.records == []
    assert after_observation.provenance.turn_evidence_at_n is False
    assert after_observation.provenance.prior_ledger_at_n_minus_1 is False
    assert after_observation.provenance.eliminated_at_turn is False
    assert after_observation.provenance.is_final is False
    assert observation_wire["persistedLedgerWire"] == persisted_fleet_ledger_to_json(
        after_observation
    )
    assert (
        fleet_services.persistence.evidence_mark(
            GAME_ID,
            perspective(turn),
            player_id,
        )
        == mark_before_observation
    )

    finalization_wire = {
        "persistedLedgerWire": persisted_fleet_ledger_to_json(_ship_ledger(player_id)),
        "materializeTurn": turn_number,
        "fleetPersistLeg": "finalization",
        "playerInvalidationGeneration": 0,
    }
    finalization_deferred = FleetPersistencePolicy().persist(ctx, compute_scope, finalization_wire)
    assert finalization_deferred is not None
    assert ledger_persisted_events == []
    finalization_deferred()
    assert ledger_persisted_events == [(turn_number, player_id)]
    assert fleet_services.persistence.has_final_ledger(
        GAME_ID,
        perspective(turn),
        turn_number,
        player_id,
    )
    stored = fleet_services.persistence.get_ledger(
        GAME_ID,
        perspective(turn),
        turn_number,
        player_id,
    )
    assert stored is not None
    assert stored.ledger.records == []
    assert stored.provenance.turn_evidence_at_n is False
    assert stored.provenance.prior_ledger_at_n_minus_1 is False
    assert stored.provenance.eliminated_at_turn is True
    assert stored.provenance.is_final is True
    hydrated = FleetPersistencePolicy().satisfied_result_wire(ctx, compute_scope)
    assert hydrated == {
        "persistedLedgerWire": persisted_fleet_ledger_to_json(stored),
        "persistedLedgerEvidenceGaps": [],
    }
    complete = wire_materialized_complete_event(
        persisted_fleet_ledger_from_json(hydrated["persistedLedgerWire"])
    )
    assert complete == {
        "type": "complete",
        "isFinal": True,
        "summary": "Fleet ledger materialization complete.",
    }


def test_eliminated_job_wire_reads_the_player_epoch(sample_turn, persistence):
    """An eliminated player's job wire carries the current epoch, not a default of 0."""
    player_id = first_player_id(sample_turn)
    turn_number = 24
    turn = _stamp_player(
        sample_turn,
        player_id,
        status=3,
        statusturn=turn_number,
        turn_number=turn_number,
        username="dead",
    )
    ctx = export_chain_query_context(
        turn,
        persistence=persistence,
        stored_turns={turn_number: turn},
    )
    fleet_services = ctx.export_services[_FLEET]
    fleet_services.persistence.bump_player_and_turn_invalidations(
        GAME_ID,
        perspective(turn),
        player_id,
        (turn_number,),
    )
    expected = fleet_services.persistence.player_invalidation_generation(
        GAME_ID,
        perspective(turn),
        player_id,
    )
    assert expected == 1
    job_wire = build_fleet_materialization_leg_job_wire(
        ComputeScope(
            analytic_id=_FLEET,
            game_id=GAME_ID,
            perspective=perspective(turn),
            turn=turn_number,
            player_id=player_id,
        ),
        dependency_outputs=DependencyOutputs(),
        ctx=ctx,
        submission_open=explicit_submission_open(),
    )
    assert job_wire["eliminatedAtTurn"] is True
    assert job_wire["playerInvalidationGeneration"] == expected


def test_turn_before_elimination_keeps_prior_fleet_and_scores_gate(sample_turn, persistence):
    player_id = first_player_id(sample_turn)
    turn = _stamp_player(
        sample_turn,
        player_id,
        status=3,
        statusturn=24,
        turn_number=23,
        username="dead",
    )
    ctx = export_chain_query_context(
        turn,
        persistence=persistence,
        stored_turns={23: turn},
    )
    enable_backfill_earlier_turns(ctx)
    walk = walk_dependency_tree(
        ctx,
        _FLEET,
        _scope(turn, player_id),
        visiting=set(),
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )
    assert walk.turn_unavailable == "turn_not_stored"
    assert walk.unavailable_turn == 22

    result_wire = {
        "persistedLedgerWire": persisted_fleet_ledger_to_json(_ship_ledger(player_id)),
        "materializeTurn": 23,
        "fleetPersistLeg": "finalization",
        "playerInvalidationGeneration": 0,
    }
    with pytest.raises(FleetScoresEvidenceOpenError) as raised:
        FleetPersistencePolicy().persist(
            ctx,
            ComputeScope(
                analytic_id=_FLEET,
                game_id=GAME_ID,
                perspective=perspective(turn),
                turn=23,
                player_id=player_id,
            ),
            result_wire,
        )
    assert raised.value.recovery is not None
    assert raised.value.recovery.step_kind == "tier_solve"


def test_finalization_checks_the_wire_ledger_player_without_decoding_records(
    sample_turn, persistence
):
    player_id = first_player_id(sample_turn)
    turn = _stamp_player(sample_turn, player_id, status=3, statusturn=24, turn_number=24)
    ctx = export_chain_query_context(turn, persistence=persistence, stored_turns={24: turn})
    scope = ComputeScope(
        analytic_id=_FLEET,
        game_id=GAME_ID,
        perspective=perspective(turn),
        turn=24,
        player_id=player_id,
    )

    def finalization_wire(wire_player_id: int) -> dict[str, object]:
        return {
            "persistedLedgerWire": {
                "ledger": {"playerId": wire_player_id, "records": "not decodable"},
            },
            "fleetPersistLeg": "finalization",
            "playerInvalidationGeneration": 0,
        }

    with pytest.raises(ValueError, match="player does not match scope"):
        FleetPersistencePolicy().persist(ctx, scope, finalization_wire(player_id + 1))
    FleetPersistencePolicy().persist(ctx, scope, finalization_wire(player_id))

    assert ctx.export_services[_FLEET].persistence.has_final_ledger(
        GAME_ID, perspective(turn), 24, player_id
    )


@pytest.mark.parametrize(
    ("statusturn", "turn_number", "expected"),
    [(23, 23, False), (22, 23, False), (24, 23, True)],
    ids=["eliminated_this_turn", "eliminated_earlier", "elimination_later"],
)
def test_player_has_on_walk_root_only_when_not_eliminated_on_the_shell_turn(
    sample_turn, statusturn, turn_number, expected
):
    player_id = first_player_id(sample_turn)
    turn = _stamp_player(
        sample_turn,
        player_id,
        status=3,
        statusturn=statusturn,
        turn_number=turn_number,
    )
    assert player_has_on_walk_root(turn, player_id) is expected


def test_player_has_on_walk_root_for_a_living_or_absent_player(sample_turn):
    player_id = first_player_id(sample_turn)
    turn = _stamp_player(sample_turn, player_id, status=1, statusturn=0, turn_number=23)
    assert player_has_on_walk_root(turn, player_id) is True
    assert player_has_on_walk_root(turn, 9999) is True


def _prior_fleet_edges(sample_turn, persistence, *, status: int, backfill_earlier_turns: bool):
    player_id = first_player_id(sample_turn)
    turn = _stamp_player(sample_turn, player_id, status=status, statusturn=23, turn_number=23)
    ctx = export_chain_query_context(turn, persistence=persistence, stored_turns={23: turn})
    scope = ExportScope(
        game_id=GAME_ID,
        perspective=perspective(sample_turn),
        turn=23,
        player_id=player_id,
    )
    return off_mode_ensure_dependencies(ctx, scope, backfill_earlier_turns=backfill_earlier_turns)


@pytest.mark.parametrize(
    "backfill_earlier_turns", [False, True], ids=["backfill_off", "backfill_on"]
)
def test_prior_fleet_edge_is_dropped_for_a_player_eliminated_on_the_turn(
    sample_turn, persistence, backfill_earlier_turns
):
    edges = _prior_fleet_edges(
        sample_turn, persistence, status=3, backfill_earlier_turns=backfill_earlier_turns
    )
    assert edges == ()


def test_prior_fleet_edge_is_kept_for_a_living_player_when_backfill_is_on(sample_turn, persistence):
    edges = _prior_fleet_edges(sample_turn, persistence, status=1, backfill_earlier_turns=True)
    assert edges == OFF_MODE_PRIOR_FLEET


def test_slot_takeover_does_not_short_circuit(sample_turn, persistence):
    player_id = first_player_id(sample_turn)
    turn = _stamp_player(
        sample_turn,
        player_id,
        status=1,
        statusturn=90,
        turn_number=90,
        username="dead",
    )
    ctx = export_chain_query_context(
        turn,
        persistence=persistence,
        stored_turns={90: turn},
    )
    enable_backfill_earlier_turns(ctx)
    walk = walk_dependency_tree(
        ctx,
        _FLEET,
        _scope(turn, player_id),
        visiting=set(),
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )
    assert walk.turn_unavailable == "turn_not_stored"
    assert walk.unavailable_turn == 89

    result_wire = {
        "persistedLedgerWire": persisted_fleet_ledger_to_json(_ship_ledger(player_id)),
        "materializeTurn": 90,
        "fleetPersistLeg": "finalization",
        "playerInvalidationGeneration": 0,
    }
    with pytest.raises(FleetScoresEvidenceOpenError) as raised:
        FleetPersistencePolicy().persist(
            ctx,
            ComputeScope(
                analytic_id=_FLEET,
                game_id=GAME_ID,
                perspective=perspective(turn),
                turn=90,
                player_id=player_id,
            ),
            result_wire,
        )
    assert raised.value.recovery is not None
    assert raised.value.recovery.step_kind == "tier_solve"


def _prefix_chain_turn(sample_turn, player_id: int, *, eliminated: bool):
    """First stored RST above the accelerated floor -- skip-missing-prefix path."""
    from api.concepts.accelerated_scoreboard import accelerated_ensure_floor

    first_stored = 5
    turn = _stamp_player(
        sample_turn,
        player_id,
        status=3 if eliminated else 1,
        statusturn=first_stored if eliminated else 1,
        turn_number=first_stored,
        username="dead" if eliminated else None,
    )
    chain_floor = accelerated_ensure_floor(turn.settings, first_stored)
    assert first_stored > chain_floor
    return turn, first_stored


def test_eliminated_missing_prefix_skips_baseline(sample_turn, memory_backend):
    from api.analytics.fleet.chain import (
        _GapFillCoherence,
        _materialize_fleet_ledger_chain_for_player,
    )
    from api.analytics.fleet.persistence import FleetSnapshotPersistenceService

    player_id = first_player_id(sample_turn)
    turn, _first_stored = _prefix_chain_turn(sample_turn, player_id, eliminated=True)
    stored = {turn.settings.turn: turn}
    fleet_persistence = FleetSnapshotPersistenceService(memory_backend)
    perspective_id = perspective(turn)
    coherence = _GapFillCoherence(
        fleet_persistence,
        GAME_ID,
        perspective_id,
        player_id,
        fleet_persistence.player_invalidation_generation(GAME_ID, perspective_id, player_id),
    )
    with patch(
        "api.analytics.fleet.chain.ensure_fleet_baseline_for_player",
        side_effect=AssertionError("eliminated prefix must not load a baseline"),
    ):
        persisted = _materialize_fleet_ledger_chain_for_player(
            fleet_persistence,
            GAME_ID,
            perspective_id,
            player_id,
            turn,
            turns=fleet_turn_reads_over(stored.get),
            inference_materialization=None,
            coherence=coherence,
            turn_context_cache={},
            scope_views=PROCESS_SCOPE_NODE_VIEWS,
        )
    assert persisted.ledger.records == []
    assert persisted.provenance.eliminated_at_turn is True
    assert persisted.provenance.is_final is True
    assert fleet_persistence.has_final_ledger(
        GAME_ID, perspective_id, turn.settings.turn, player_id
    )


def test_living_missing_prefix_loads_baseline(sample_turn, memory_backend):
    from api.analytics.fleet.chain import (
        _GapFillCoherence,
        _materialize_fleet_ledger_chain_for_player,
        ensure_fleet_baseline_for_player,
    )
    from api.analytics.fleet.persistence import FleetSnapshotPersistenceService

    player_id = first_player_id(sample_turn)
    turn, _first_stored = _prefix_chain_turn(sample_turn, player_id, eliminated=False)
    stored = {turn.settings.turn: turn}
    fleet_persistence = FleetSnapshotPersistenceService(memory_backend)
    perspective_id = perspective(turn)
    coherence = _GapFillCoherence(
        fleet_persistence,
        GAME_ID,
        perspective_id,
        player_id,
        fleet_persistence.player_invalidation_generation(GAME_ID, perspective_id, player_id),
    )
    baseline_calls: list[tuple[object, ...]] = []
    real_baseline = ensure_fleet_baseline_for_player

    def tracking_baseline(*args, **kwargs):
        baseline_calls.append(args)
        return real_baseline(*args, **kwargs)

    with patch(
        "api.analytics.fleet.chain.ensure_fleet_baseline_for_player",
        side_effect=tracking_baseline,
    ):
        persisted = _materialize_fleet_ledger_chain_for_player(
            fleet_persistence,
            GAME_ID,
            perspective_id,
            player_id,
            turn,
            turns=fleet_turn_reads_over(stored.get),
            inference_materialization=None,
            coherence=coherence,
            turn_context_cache={},
            scope_views=PROCESS_SCOPE_NODE_VIEWS,
        )
    assert len(baseline_calls) == 1
    assert persisted.provenance.eliminated_at_turn is False
    assert (
        fleet_persistence.get_ledger(GAME_ID, perspective_id, turn.settings.turn, player_id)
        is not None
    )
