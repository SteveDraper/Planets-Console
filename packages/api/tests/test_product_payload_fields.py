"""Unit tests for shared inference product-field policy."""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference.inference_accelerated import (
    build_accelerated_backfill_stream_row_complete,
)
from api.analytics.military_score_inference.inference_api_payload import (
    FUNCTIONAL_LEFTOVER_STATUSES,
    INFERENCE_ADMISSION_SKIP_STATUSES,
    product_payload_fields,
    product_payload_from_result,
)
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_MODERATE_RESIDUAL,
)
from api.analytics.military_score_inference.uncharacterized_roster import (
    STATUS_UNCHARACTERIZED_ROSTER,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    ExactSetDeparturePin,
    ExactSetPinRecord,
    LatticeSignature,
    PlaceholderBuild,
    PlaceholderDeparture,
    UnknownLossBoundLeftover,
)
from api.serialization.uncharacterized_roster import (
    departure_pins_to_json,
    lattice_signature_to_json,
    leftover_to_json,
    placeholder_departure_to_json,
)

from tests.accelerated_segment_helpers import (
    TWO_SEGMENTS,
    batch_backfill_payload,
    solved_segment,
)

_ROSTER_LEFTOVER = {"kind": "unknown_loss_bound", "lowerBound2x": 800}
_ROSTER_SIGNATURES = [
    {"shipClass": "warship", "build": {"id": "unknown_military_ship", "count": 1}}
]

_PINS = (
    ExactSetDeparturePin(
        ship_class="warship",
        records=(ExactSetPinRecord(record_id="r1", disposition="lost"),),
    ),
)
_PINNED_RESULT = InferenceResult(
    status=STATUS_EXACT, solutions=(), diagnostics={}, departure_pins=_PINS
)


@pytest.mark.parametrize("status", sorted(INFERENCE_ADMISSION_SKIP_STATUSES))
def test_skip_strips_leftover_even_if_source_carried_it(status: str):
    product = product_payload_fields(status, leftover=22)
    assert product.status == status
    assert product.unexplained_military_delta_2x is None
    assert product.placeholders == []


@pytest.mark.parametrize("status", sorted(FUNCTIONAL_LEFTOVER_STATUSES))
def test_residual_none_placeholders_emits_empty_list(status: str):
    product = product_payload_fields(status, leftover=22)
    assert product.status == status
    assert product.placeholders == []
    assert product.unexplained_military_delta_2x == 22


@pytest.mark.parametrize("status", sorted(FUNCTIONAL_LEFTOVER_STATUSES))
def test_residual_exposes_zero_leftover(status: str):
    product = product_payload_fields(status, leftover=0)
    assert product.status == status
    assert product.placeholders == []
    assert product.unexplained_military_delta_2x == 0


def test_exact_omits_leftover_and_placeholders_when_source_omits_them():
    product = product_payload_fields(STATUS_EXACT, leftover=22)
    assert product.status == STATUS_EXACT
    assert product.placeholders is None
    assert product.unexplained_military_delta_2x is None


def test_exact_keeps_source_placeholders_and_omits_leftover():
    product = product_payload_fields(STATUS_EXACT, leftover=22, placeholders=[])
    assert product.status == STATUS_EXACT
    assert product.placeholders == []
    assert product.unexplained_military_delta_2x is None
    assert product.leftover is None
    assert product.lattice_signatures is None
    assert product.departure_pins is None


def test_exact_keeps_departure_pins_when_source_carries_them():
    pins = [
        {
            "kind": "exact_set",
            "shipClass": "warship",
            "records": [{"recordId": "r1", "disposition": "lost"}],
        }
    ]
    product = product_payload_fields(STATUS_EXACT, leftover=22, departure_pins=pins)
    assert product.departure_pins == pins
    assert product.unexplained_military_delta_2x is None


def test_product_payload_from_result_threads_departure_pins():
    product = product_payload_from_result(_PINNED_RESULT)
    assert product.departure_pins == departure_pins_to_json(_PINS)


def test_stream_backfill_row_keeps_its_segment_departure_pins(sample_turn):
    window, _reported = TWO_SEGMENTS
    complete = build_accelerated_backfill_stream_row_complete(
        sample_turn.scores[0],
        sample_turn,
        target_host_turn=window.host_turn,
        source_turn_number=3,
        source_turn=sample_turn,
        segment_solves=(solved_segment(window, _PINNED_RESULT),),
    )
    assert complete.result.departure_pins == _PINS
    assert complete.wire_payload.departure_pins == departure_pins_to_json(_PINS)


def test_batch_backfill_row_keeps_its_segment_departure_pins(sample_turn, monkeypatch):
    window, _reported = TWO_SEGMENTS
    payload = batch_backfill_payload(
        monkeypatch, sample_turn, solved_segment(window, _PINNED_RESULT)
    )
    assert payload["departurePins"] == departure_pins_to_json(_PINS)


def test_batch_backfill_row_keeps_its_refused_segment_product(sample_turn, monkeypatch):
    departure = PlaceholderDeparture(ship_class="warship", count=1)
    signature = LatticeSignature(
        ship_class="warship",
        build=PlaceholderBuild(id="unknown_military_ship", count=1, build_slot_usage=1, hull_id=-1),
        departure=departure,
    )
    leftover = UnknownLossBoundLeftover(lower_bound_2x=800)
    refused = InferenceResult(
        status=STATUS_UNCHARACTERIZED_ROSTER,
        solutions=(),
        diagnostics={},
        placeholder_departures=(departure,),
        leftover=leftover,
        lattice_signatures=(signature,),
    )
    window, _reported = TWO_SEGMENTS
    payload = batch_backfill_payload(monkeypatch, sample_turn, solved_segment(window, refused))
    assert payload["status"] == STATUS_UNCHARACTERIZED_ROSTER
    assert payload["leftover"] == leftover_to_json(leftover)
    assert payload["placeholders"] == [placeholder_departure_to_json(departure)]
    assert payload["latticeSignatures"] == [lattice_signature_to_json(signature)]


def test_roster_keeps_tagged_leftover_and_signatures():
    product = product_payload_fields(
        STATUS_UNCHARACTERIZED_ROSTER,
        leftover=22,
        tagged_leftover=_ROSTER_LEFTOVER,
        lattice_signatures=_ROSTER_SIGNATURES,
    )
    assert product.status == STATUS_UNCHARACTERIZED_ROSTER
    assert product.placeholders == []
    assert product.unexplained_military_delta_2x is None
    assert product.leftover == _ROSTER_LEFTOVER
    assert product.lattice_signatures == _ROSTER_SIGNATURES


def test_residual_drops_tagged_leftover_and_signatures():
    product = product_payload_fields(
        STATUS_MODERATE_RESIDUAL,
        leftover=22,
        tagged_leftover=_ROSTER_LEFTOVER,
        lattice_signatures=_ROSTER_SIGNATURES,
    )
    assert product.unexplained_military_delta_2x == 22
    assert product.leftover is None
    assert product.lattice_signatures is None
