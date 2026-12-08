"""Fleet table NDJSON stream helpers: player scheduling, multiplexing, and lifecycle."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Literal

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.evidence import fleet_ledger_evidence_gaps, fleet_ledger_is_ensure_final
from api.analytics.fleet.fleet_table_player_run import (
    FleetPlayerStreamSession,
    ScheduledFleetPlayer,
    wire_cached_player_events,
)
from api.analytics.fleet.fleet_table_stream_scheduler import (
    FleetPlayerRegistration,
    FleetTableStreamScheduler,
    get_fleet_table_stream_scheduler,
)
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.injected_services import FleetComputeServices
from api.analytics.fleet.observation_ingest import turn_load_sighting_ledger
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.table_wire import fleet_acquisition_ledger_to_table_wire
from api.models.game import TurnInfo
from api.streaming.table_stream.multiplex import (
    drain_available_multiplex_events as _drain_available_multiplex_events,
)
from api.streaming.table_stream.multiplex import (
    iter_multiplexed_stream_events,
)
from api.streaming.table_stream.scoped_connect import iter_table_stream_connect_with_scope
from api.transport.fleet_table_stream import (
    fleet_ledger_roster_paint_event,
    fleet_sightings_roster_paint_event,
)

_TERMINAL_EVENT_TYPES = frozenset({"complete", "error"})


@dataclass(frozen=True)
class CachedCompletePlayerAdmission:
    kind: Literal["cached"] = "cached"
    events: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True)
class SchedulePlayerAdmission:
    """Compute with no paint first; the run uses ``turn``, the turn admission read."""

    turn: TurnInfo
    kind: Literal["schedule"] = "schedule"


@dataclass(frozen=True)
class RosterThenScheduleAdmission:
    """Show a stored ledger or this turn's sightings, then keep computing.

    The run uses ``turn``, the turn ``events`` were painted from.
    """

    turn: TurnInfo
    kind: Literal["roster_then_schedule"] = "roster_then_schedule"
    events: tuple[dict[str, object], ...] = ()


PlayerStreamAdmission = (
    CachedCompletePlayerAdmission | SchedulePlayerAdmission | RosterThenScheduleAdmission
)


def tag_fleet_table_stream_event(
    event: dict[str, object],
    *,
    player_id: int,
) -> dict[str, object]:
    if "playerId" in event:
        return event
    return {**event, "playerId": player_id}


def resolve_player_stream_admission(
    persistence: FleetSnapshotPersistenceService,
    *,
    game_id: int,
    perspective: int,
    turn_number: int,
    player_id: int,
    turn: TurnInfo,
    force_schedule: bool = False,
) -> PlayerStreamAdmission:
    """Decide whether a fleet table player is cached-complete or needs scheduling.

    An ensure-final stored ledger short-circuits as cached-complete. Any other
    stored ledger is painted immediately with its evidence gaps, then scheduled.
    A missing ledger paints this turn's sighted ships, which carry no gaps. The
    mark is read once, and ensure-final and the gaps are both decided on that
    snapshot. ``force_schedule`` skips the paint and recomputes.
    """
    if force_schedule:
        return SchedulePlayerAdmission(turn=turn)
    persisted = persistence.get_ledger(game_id, perspective, turn_number, player_id)
    if persisted is None:
        sightings = turn_load_sighting_ledger(turn, player_id, perspective=perspective)
        return RosterThenScheduleAdmission(
            turn=turn,
            events=(
                fleet_sightings_roster_paint_event(
                    ledger=fleet_acquisition_ledger_to_table_wire(sightings, turn=turn),
                ),
            ),
        )
    mark = persistence.evidence_mark(game_id, perspective, player_id)
    if fleet_ledger_is_ensure_final(persisted, turn_number=turn_number, mark=mark):
        return CachedCompletePlayerAdmission(events=wire_cached_player_events(persisted, turn=turn))
    return RosterThenScheduleAdmission(
        turn=turn,
        events=(
            fleet_ledger_roster_paint_event(
                ledger=fleet_acquisition_ledger_to_table_wire(persisted.ledger, turn=turn),
                evidence_gaps=fleet_ledger_evidence_gaps(
                    persisted,
                    turn_number=turn_number,
                    mark=mark,
                ),
            ),
        ),
    )


def schedule_fleet_player_run(
    scheduler: FleetTableStreamScheduler,
    *,
    turn: TurnInfo,
    player_id: int,
    game_id: int,
    perspective: int,
    fleet_services: FleetComputeServices,
    persistence: FleetSnapshotPersistenceService,
    query_context: AnalyticQueryContext,
    stream_token: str,
) -> FleetPlayerRegistration | None:
    """Admit one player run; return its registration, or None when ``stream_token`` lost the scope.

    Does not submit. The caller runs the registration's ``admission_submit``.
    """
    return scheduler.enqueue_player_run(
        FleetPlayerStreamSession(
            player_id=player_id,
            turn=turn,
            game_id=game_id,
            perspective=perspective,
        ),
        fleet_services=fleet_services,
        persistence=persistence,
        query_context=query_context,
        stream_token=stream_token,
    )


def _fleet_multiplex_event_to_wire_events(
    row: ScheduledFleetPlayer,
    raw_event: dict[str, object],
) -> Iterator[dict[str, object]]:
    yield raw_event


def drain_available_multiplex_events(
    players: tuple[ScheduledFleetPlayer, ...],
    *,
    tag_player_id: bool,
) -> Iterator[dict[str, object]]:
    """Yield any events already queued without blocking."""
    return _drain_available_multiplex_events(
        players,
        tag_player_id=tag_player_id,
        event_to_wire_events=_fleet_multiplex_event_to_wire_events,
        tag_event=lambda event, player_id: tag_fleet_table_stream_event(
            event,
            player_id=player_id,
        ),
        terminal_types=_TERMINAL_EVENT_TYPES,
    )


def iter_multiplexed_fleet_table_events(
    players: tuple[ScheduledFleetPlayer, ...],
    *,
    tag_player_id: bool,
    is_stream_active: Callable[[], bool] | None = None,
    player_provider: Callable[[], tuple[ScheduledFleetPlayer, ...]] | None = None,
    pending_events_provider: Callable[[], list[dict[str, object]]] | None = None,
    wake_event: object | None = None,
) -> Iterator[dict[str, object]]:
    """Round-robin blocking reads across player event queues until players finish."""
    return iter_multiplexed_stream_events(
        players,
        tag_player_id=tag_player_id,
        is_stream_active=is_stream_active,
        row_provider=player_provider,
        pending_events_provider=pending_events_provider,
        wake_event=wake_event,
        event_to_wire_events=_fleet_multiplex_event_to_wire_events,
        tag_event=lambda event, player_id: tag_fleet_table_stream_event(
            event,
            player_id=player_id,
        ),
        terminal_types=_TERMINAL_EVENT_TYPES,
    )


def iter_fleet_table_stream_events(
    turn: TurnInfo,
    player_ids: tuple[int, ...],
    *,
    game_id: int,
    perspective: int,
    fleet_services: FleetComputeServices,
    persistence: FleetSnapshotPersistenceService,
    query_context: AnalyticQueryContext,
    scheduler: FleetTableStreamScheduler | None = None,
    reload_host_turn: Callable[[], TurnInfo] | None = None,
) -> Iterator[dict[str, object]]:
    """Yield tagged fleet table events for all requested players on one NDJSON stream.

    Connect admits every requested player (cached finals may short-circuit), then
    multiplexes all active player queues onto one wire -- same pattern as scores
    ``iter_table_stream_connect_with_scope``. Pool completions for any admitted
    player reach the SPA as they finish; wire order is completion order, not
    admission-order serialization.
    """
    from api.analytics.fleet.fleet_table_stream_controller import FleetTableStreamController

    turn_number = turn.settings.turn
    stream_scope = FleetTableStreamScope(
        game_id=game_id,
        perspective=perspective,
        turn_number=turn_number,
    )
    resolved_scheduler = scheduler or get_fleet_table_stream_scheduler()

    def policy_factory(stream_token: str):
        from api.analytics.fleet.fleet_table_stream_connect_policy import (
            FleetTableStreamConnectPolicy,
        )

        controller = FleetTableStreamController(
            scope=stream_scope,
            stream_token=stream_token,
            turn=turn,
            reload_host_turn=reload_host_turn,
            player_ids=player_ids,
            scheduler=resolved_scheduler,
            fleet_services=fleet_services,
            persistence=persistence,
            query_context=query_context,
        )
        return FleetTableStreamConnectPolicy(
            controller=controller,
            scheduler=resolved_scheduler,
            stream_token=stream_token,
        )

    yield from iter_table_stream_connect_with_scope(
        scheduler=resolved_scheduler,
        scope=stream_scope,
        policy_factory=policy_factory,
        player_ids=player_ids,
    )
