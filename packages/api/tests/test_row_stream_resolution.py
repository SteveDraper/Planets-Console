"""Unit tests for shared table-stream row resolution and terminal routing."""

from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.row_stream_resolution import (
    RowStreamDelivery,
    RowStreamResolution,
    RowStreamResolutionState,
    RowStreamResolutionTrigger,
    SoftTransition,
)
from api.streaming.table_stream.row_stream_resolution_registry import (
    get_stream_resolution,
    reset_stream_resolution_registry_for_tests,
    transition_soft_provisional,
    transition_stream_resolution,
)
from api.streaming.table_stream.terminal_route import TerminalRoute, route_terminal


def test_soft_provisional_upgrades_to_hard_complete() -> None:
    resolution = RowStreamResolution()

    assert (
        resolution.transition(RowStreamResolutionTrigger.SOFT_PROVISIONAL)
        is RowStreamDelivery.DELIVER
    )
    assert resolution.state is RowStreamResolutionState.SOFT_PROVISIONAL
    assert (
        resolution.transition(RowStreamResolutionTrigger.DURABLE_COMPLETE)
        is RowStreamDelivery.UPGRADE
    )
    assert resolution.state is RowStreamResolutionState.HARD_TERMINAL


def test_hard_terminal_silences_later_peer_failure() -> None:
    resolution = RowStreamResolution()

    resolution.transition(RowStreamResolutionTrigger.DURABLE_COMPLETE)

    assert (
        resolution.transition(RowStreamResolutionTrigger.DURABLE_FAILURE)
        is RowStreamDelivery.SILENCE
    )
    assert resolution.state is RowStreamResolutionState.HARD_TERMINAL


def test_soft_provisional_delivers_later_durable_failure() -> None:
    resolution = RowStreamResolution()

    resolution.transition(RowStreamResolutionTrigger.SOFT_PROVISIONAL)

    assert (
        resolution.transition(RowStreamResolutionTrigger.DURABLE_FAILURE)
        is RowStreamDelivery.DELIVER
    )
    assert resolution.state is RowStreamResolutionState.HARD_TERMINAL


def test_missed_admission_replaces_provisional_claim_with_failure() -> None:
    resolution = RowStreamResolution()

    resolution.transition(RowStreamResolutionTrigger.SOFT_PROVISIONAL)

    assert (
        resolution.transition(RowStreamResolutionTrigger.ADMISSION_MISSED)
        is RowStreamDelivery.DELIVER
    )
    assert resolution.state is RowStreamResolutionState.HARD_TERMINAL


def test_cancel_silences_later_non_complete_triggers() -> None:
    for trigger in (
        RowStreamResolutionTrigger.DURABLE_FAILURE,
        RowStreamResolutionTrigger.SOFT_PROVISIONAL,
        RowStreamResolutionTrigger.ADMISSION_MISSED,
        RowStreamResolutionTrigger.CANCELED,
    ):
        resolution = RowStreamResolution()
        assert (
            resolution.transition(RowStreamResolutionTrigger.CANCELED) is RowStreamDelivery.SILENCE
        )
        assert resolution.state is RowStreamResolutionState.CANCELED

        assert resolution.transition(trigger) is RowStreamDelivery.SILENCE
        assert resolution.state is RowStreamResolutionState.CANCELED


def test_cancel_upgrades_once_on_durable_complete() -> None:
    resolution = RowStreamResolution()
    resolution.transition(RowStreamResolutionTrigger.CANCELED)

    assert (
        resolution.transition(RowStreamResolutionTrigger.DURABLE_COMPLETE)
        is RowStreamDelivery.UPGRADE
    )
    assert resolution.state is RowStreamResolutionState.HARD_TERMINAL
    assert (
        resolution.transition(RowStreamResolutionTrigger.DURABLE_COMPLETE)
        is RowStreamDelivery.SILENCE
    )
    assert resolution.state is RowStreamResolutionState.HARD_TERMINAL


def test_multiplex_closed_independent_of_fsm_state() -> None:
    reset_stream_resolution_registry_for_tests()
    try:
        stream_drain.close("open-closed")
        assert stream_drain.is_closed("open-closed")
        transition_stream_resolution(
            "open-closed",
            RowStreamResolutionTrigger.SOFT_PROVISIONAL,
        )
        assert stream_drain.is_closed("open-closed")
        assert stream_drain.reopen_if_soft("open-closed")
        assert not stream_drain.is_closed("open-closed")
        transition_stream_resolution(
            "open-closed",
            RowStreamResolutionTrigger.DURABLE_COMPLETE,
        )
        stream_drain.close("open-closed")
        assert not stream_drain.reopen_if_soft("open-closed")
        assert stream_drain.is_closed("open-closed")
    finally:
        reset_stream_resolution_registry_for_tests()


def test_route_terminal_uses_multiplex_closed_not_finished_set() -> None:
    reset_stream_resolution_registry_for_tests()
    try:
        assert route_terminal(RowStreamDelivery.DELIVER, "never-closed") is TerminalRoute.QUEUE
        stream_drain.close("drain-closed")
        assert route_terminal(RowStreamDelivery.DELIVER, "drain-closed") is TerminalRoute.PENDING
        assert route_terminal(RowStreamDelivery.UPGRADE, "never-closed") is TerminalRoute.PENDING
        assert route_terminal(RowStreamDelivery.SILENCE, "drain-closed") is TerminalRoute.SILENCE
    finally:
        reset_stream_resolution_registry_for_tests()


def test_transition_soft_provisional_delivers_once_then_reports_already_soft() -> None:
    reset_stream_resolution_registry_for_tests()

    assert transition_soft_provisional("soft-run") is SoftTransition.DELIVER
    assert transition_soft_provisional("soft-run") is SoftTransition.ALREADY_SOFT
    resolution = get_stream_resolution("soft-run")
    assert resolution is not None
    assert resolution.state is RowStreamResolutionState.SOFT_PROVISIONAL


def test_transition_soft_provisional_silences_cancelled_and_hard_terminal_rows() -> None:
    reset_stream_resolution_registry_for_tests()
    stream_drain.seal_canceled("cancelled-run")
    transition_stream_resolution("hard-run", RowStreamResolutionTrigger.DURABLE_COMPLETE)

    assert transition_soft_provisional("cancelled-run") is SoftTransition.SILENCE
    assert transition_soft_provisional("hard-run") is SoftTransition.SILENCE
    assert get_stream_resolution("cancelled-run").state is RowStreamResolutionState.CANCELED
    assert get_stream_resolution("hard-run").state is RowStreamResolutionState.HARD_TERMINAL
