"""``OpenStream.settled_row`` reads a row settled past an earlier terminal only once ended."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID

from tests.production_dag_harness import STREAM_TURN
from tests.production_dag_streams import STREAM_KINDS, OpenStream

_COMPLETE = {"type": "complete", "isFinal": True, "evidenceGaps": []}


@pytest.fixture
def leave() -> threading.Event:
    """Set to end ``open_consumer``'s consumer, as its stream ending would."""
    return threading.Event()


@pytest.fixture
def open_consumer(leave: threading.Event) -> Iterator[OpenStream]:
    """A fleet stream whose consumer is still reading, with two terminals read."""
    consumer = threading.Thread(target=leave.wait, daemon=True)
    consumer.start()
    kind = STREAM_KINDS[FLEET_ANALYTIC_ID]
    yield OpenStream(
        kind=kind,
        scope=kind.scope_at(STREAM_TURN),
        events=[_COMPLETE, _COMPLETE],
        thread=consumer,
    )
    leave.set()
    consumer.join()


def test_an_open_stream_shows_its_first_settled_row(open_consumer):
    assert open_consumer.settled_row().terminal == {"type": "complete", "isFinal": True}


def test_an_open_stream_refuses_a_row_settled_past_an_earlier_terminal(open_consumer):
    with pytest.raises(AssertionError, match="only after end"):
        open_consumer.settled_row(1)


def test_an_ended_stream_shows_a_row_settled_past_an_earlier_terminal(open_consumer, leave):
    leave.set()
    assert open_consumer.thread is not None
    open_consumer.thread.join()

    assert open_consumer.settled_row(1).label is None
