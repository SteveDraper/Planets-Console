"""Fleet seeding replays one recorded chain into each test's own fleet persistence."""

from __future__ import annotations

import json
import re

from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import persisted_fleet_ledger_to_json
from api.analytics.turn_roster import iter_turn_players
from api_test_support.export_chain_test_fixtures import (
    GAME_ID,
    export_chain_query_context,
    seed_fleet_unwind_through,
)

from tests.scores_exports_helpers import inference_target_player_id

# Record and event ids are minted fresh on each materialization.
_MINTED_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _fleet_state(
    persistence: FleetSnapshotPersistenceService,
    *,
    perspective: int,
    turns: range,
    player_ids: list[int],
) -> tuple[str, dict[tuple[int, ...], int]]:
    """Stored ledgers, ids relabelled by first appearance, and the invalidation generations."""
    ledgers = {
        f"{turn}/{player_id}": persisted_fleet_ledger_to_json(
            persistence.get_ledger(GAME_ID, perspective, turn, player_id)
        )
        for turn in turns
        for player_id in persistence.list_ledger_player_ids(GAME_ID, perspective, turn)
    }
    labels: dict[str, str] = {}
    relabelled = _MINTED_ID.sub(
        lambda match: labels.setdefault(match.group(0), f"id-{len(labels)}"),
        json.dumps(ledgers, sort_keys=True),
    )
    generations = {
        (player_id,): persistence.player_invalidation_generation(GAME_ID, perspective, player_id)
        for player_id in player_ids
    } | {
        (player_id, turn): persistence.turn_invalidation_generation(
            GAME_ID, perspective, player_id, turn
        )
        for player_id in player_ids
        for turn in turns
    }
    return relabelled, generations


def test_a_replayed_seed_matches_seeding_the_chain_directly(sample_turn, persistence):
    player_id = inference_target_player_id(sample_turn)
    through_turn = sample_turn.settings.turn
    perspective = sample_turn.player.id

    replayed = export_chain_query_context(
        sample_turn, persistence=persistence, seed_fleet_prerequisites_for=player_id
    )
    direct = export_chain_query_context(sample_turn, persistence=persistence)
    seed_fleet_unwind_through(direct, through_turn=through_turn, player_id=player_id)

    state = {
        "turns": range(1, through_turn),
        "player_ids": [player.id for player in iter_turn_players(sample_turn)],
        "perspective": perspective,
    }
    replayed_state = _fleet_state(replayed.export_services["fleet"].persistence, **state)
    assert replayed_state == _fleet_state(direct.export_services["fleet"].persistence, **state)
    assert replayed_state[0] != "{}"
