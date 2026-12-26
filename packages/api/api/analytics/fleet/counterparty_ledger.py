"""A counterparty's active ships on the prior chain turn, read from fleet persistence."""

from __future__ import annotations

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.injected_services import lookup_fleet_compute_services
from api.analytics.fleet.types import CounterpartyFleet, CounterpartyFleetLoader
from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.models.game import GameSettings


def counterparty_fleet_loader(
    query_context: AnalyticQueryContext | None,
    *,
    game_id: int,
    perspective: int,
    settings: GameSettings,
    turn_number: int,
) -> CounterpartyFleetLoader | None:
    """Load each donor's active ships on ``turn_number``'s prior chain turn.

    Returns None when there is no query context, the turn starts its chain
    (``prior_chain_turn``), or fleet services are absent.

    A ledger is usable only when it is stored and ensure-final. A load reads the
    stored file and the player's evidence mark. It computes, writes and deletes
    nothing, and moves no invalidation epoch.
    """
    if query_context is None:
        return None
    prior_turn = prior_chain_turn(settings, turn_number)
    if prior_turn is None:
        return None
    services = lookup_fleet_compute_services(query_context)
    if services is None:
        return None
    persistence = services.persistence

    def load(player_id: int) -> CounterpartyFleet:
        persisted = persistence.peek_ledger(game_id, perspective, prior_turn, player_id)
        if persisted is None:
            return CounterpartyFleet(status="missing", active_records=())
        if not persistence.ledger_is_ensure_final(
            game_id, perspective, prior_turn, player_id, persisted
        ):
            return CounterpartyFleet(status="not_final", active_records=())
        return CounterpartyFleet(
            status="final",
            active_records=tuple(
                record for record in persisted.ledger.records if record.disposition == "active"
            ),
        )

    return load
