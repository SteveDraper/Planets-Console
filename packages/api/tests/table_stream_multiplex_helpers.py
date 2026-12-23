"""Shared drivers for tests that read the table-stream multiplex loops directly."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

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

# Bounds a read whose events are already queued, so only a drain left open reaches it.
_DRAINS_CLOSE_TIMEOUT_SECONDS = 5.0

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


def active_until_drains_close(
    row_provider: Callable[[], tuple[ScheduledStreamRow, ...]],
) -> Callable[[], bool]:
    """Return an ``is_stream_active`` that holds until every provided row's drain is closed.

    It raises an ``AssertionError`` naming the open runs if any drain is still open
    at the deadline, which is counted from this call.
    """
    deadline = time.monotonic() + _DRAINS_CLOSE_TIMEOUT_SECONDS

    def is_stream_active() -> bool:
        open_run_ids = [
            row.session.run_id
            for row in row_provider()
            if not stream_drain.is_closed(row.session.run_id)
        ]
        assert not open_run_ids or time.monotonic() < deadline, (
            f"runs still open after {_DRAINS_CLOSE_TIMEOUT_SECONDS}s: {open_run_ids}"
        )
        return bool(open_run_ids)

    return is_stream_active


def read_until_drains_close(
    rows: tuple[ScheduledStreamRow, ...], **loop_arguments: object
) -> list[dict[str, object]]:
    """Read the blocking loop, with the stream active until every row's drain is closed."""
    return list(
        iter_multiplexed_stream_events(
            rows,
            is_stream_active=active_until_drains_close(lambda: rows),
            wake_event=threading.Event(),
            **loop_arguments,
        )
    )
