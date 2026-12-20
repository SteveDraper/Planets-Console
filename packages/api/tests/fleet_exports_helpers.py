"""Shared fixtures and helpers for fleet export tests."""

from __future__ import annotations

from dataclasses import replace

from api.analytics.export_types import ExportScope
from api.analytics.fleet.exports import EXPORT_CATALOG
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetMaterializationProvenance,
    PersistedFleetLedger,
)
from api_test_support.export_chain_test_fixtures import export_chain_query_context
from api_test_support.fleet_compute_services_helpers import turn_chain_through
from api_test_support.game_info_test_helpers import host_processed_turn_as

from tests.scores_exports_helpers import first_player_id

__all__ = [
    "export_chain_query_context",
    "first_player_id",
    "host_turn_at",
    "materialize_fleet_tree",
    "partial_persisted_ledger",
    "turn_with_score_delta",
]


def partial_persisted_ledger(player_id: int) -> PersistedFleetLedger:
    """An empty ledger with turn evidence but no prior ledger: not ensure-final."""
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=player_id),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=False,
        ),
    )


def host_turn_at(sample_turn, turn_number: int):
    """Host-processed turn ``turn_number`` and its stored 1..turn_number chain."""
    host_turn = host_processed_turn_as(sample_turn, turn_number)
    return host_turn, turn_chain_through(host_turn)


def materialize_fleet_tree(ctx, player_id: int, *, turn: int | None = None):
    scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=turn if turn is not None else ctx.ambient_turn,
        player_id=player_id,
    )
    return EXPORT_CATALOG.materialize_export_tree(ctx, scope), scope


def turn_with_score_delta(
    sample_turn,
    *,
    turn_number: int,
    owner_id: int | None = None,
    shipchange: int = 0,
    freighterchange: int = 0,
):
    player_id = owner_id if owner_id is not None else first_player_id(sample_turn)
    turn = replace(host_processed_turn_as(sample_turn, turn_number), ships=[])
    score = replace(
        turn.scores[0],
        ownerid=player_id,
        shipchange=shipchange,
        freighterchange=freighterchange,
    )
    return replace(turn, scores=[score])
