"""Shared drivers for tests that read the table-stream multiplex loops directly."""

from __future__ import annotations

import threading

from api.analytics.fleet.fleet_table_stream_rows import (
    _TERMINAL_EVENT_TYPES as FLEET_TERMINAL_EVENT_TYPES,
)
from api.analytics.fleet.fleet_table_stream_rows import (
    _fleet_multiplex_event_to_wire_events,
    tag_fleet_table_stream_event,
)
from api.analytics.military_score_inference.inference_stream_rows import (
    _TERMINAL_EVENT_TYPES as SCORES_TERMINAL_EVENT_TYPES,
)
from api.analytics.military_score_inference.inference_stream_rows import (
    _inference_multiplex_event_to_wire_events,
    tag_inference_stream_event,
)
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.multiplex import (
    ScheduledStreamRow,
    iter_multiplexed_stream_events,
)

# Each analytic's own mapping, tagging and terminal types, as keyword arguments
# for either multiplex loop.
FLEET_WIRE_ARGUMENTS: dict[str, object] = {
    "tag_player_id": True,
    "event_to_wire_events": _fleet_multiplex_event_to_wire_events,
    "tag_event": lambda event, player_id: tag_fleet_table_stream_event(event, player_id=player_id),
    "terminal_types": FLEET_TERMINAL_EVENT_TYPES,
}
SCORES_WIRE_ARGUMENTS: dict[str, object] = {
    "tag_player_id": True,
    "event_to_wire_events": _inference_multiplex_event_to_wire_events,
    "tag_event": lambda event, player_id: tag_inference_stream_event(event, player_id=player_id),
    "terminal_types": SCORES_TERMINAL_EVENT_TYPES,
}


def has_open_drain(rows: tuple[ScheduledStreamRow, ...]) -> bool:
    return any(not stream_drain.is_closed(row.session.run_id) for row in rows)


def read_until_drains_close(
    rows: tuple[ScheduledStreamRow, ...], **loop_arguments: object
) -> list[dict[str, object]]:
    """Read the blocking loop, with the stream active until every row's drain is closed."""
    return list(
        iter_multiplexed_stream_events(
            rows,
            is_stream_active=lambda: has_open_drain(rows),
            wake_event=threading.Event(),
            **loop_arguments,
        )
    )
