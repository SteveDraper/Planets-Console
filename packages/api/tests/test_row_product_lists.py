"""Row product lists that tell empty from absent, through result builders and durable copies.

An empty list stays empty and an absent one stays absent on every path.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from api.analytics.military_score_inference.donor_arrivals import DonorLedgerCoverage
from api.analytics.military_score_inference.host_turn_targets import (
    functional_host_turn_target_from_segment_payload,
    host_turn_functional_target_from_persistence_dict,
    host_turn_functional_target_to_persistence_dict,
    host_turn_functional_target_to_wire_dict,
)
from api.analytics.military_score_inference.inference_accelerated import (
    build_accelerated_segment_payload,
)
from api.analytics.military_score_inference.inference_api_payload import inference_api_payload
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.row_complete_factory import (
    row_complete_with_summary,
    stopped_row_complete_from_base,
)
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.military_score_inference.uncharacterized_roster_types import DepartureReceiver
from api.transport.inference_stream_wire import inference_api_payload_to_wire_complete

from tests.accelerated_segment_helpers import (
    TWO_SEGMENTS,
    accelerated_split_orchestration,
    batch_backfill_payload,
    finished_row_complete,
    solved_segment,
    window_backfill_orchestration,
)


@dataclass(frozen=True)
class ProductList:
    """One result field, its wire key, and a value of it in both forms (None is absent)."""

    result_field: str
    wire_key: str
    value: tuple[object, ...] | None
    wire: list[dict[str, object]] | None

    def result(self) -> InferenceResult:
        return InferenceResult(
            status=STATUS_EXACT, solutions=(), diagnostics={}, **{self.result_field: self.value}
        )

    def entry_of(self, payload: dict[str, object]) -> dict[str, object]:
        return {key: value for key, value in payload.items() if key == self.wire_key}

    @property
    def expected_entry(self) -> dict[str, object]:
        return {} if self.wire is None else {self.wire_key: self.wire}


def _product_lists(
    result_field: str, wire_key: str, value: object, wire: dict[str, object]
) -> list[object]:
    return [
        pytest.param(ProductList(result_field, wire_key, (value,), [wire]), id=f"{wire_key}-some"),
        pytest.param(ProductList(result_field, wire_key, (), []), id=f"{wire_key}-empty"),
        pytest.param(ProductList(result_field, wire_key, None, None), id=f"{wire_key}-absent"),
    ]


PRODUCT_LISTS = pytest.mark.parametrize(
    "product_list",
    [
        *_product_lists(
            "departure_receivers",
            "departureReceivers",
            DepartureReceiver(ship_class="warship", player_id=5, max_count=1, shared_total=1),
            {"shipClass": "warship", "playerId": 5, "maxCount": 1, "sharedTotal": 1},
        ),
        *_product_lists(
            "donor_ledgers",
            "donorLedgers",
            DonorLedgerCoverage(
                player_id=3, status="partial", unpriced_warships=2, inferred_warships=1
            ),
            {"playerId": 3, "status": "partial", "unpricedWarships": 2, "inferredWarships": 1},
        ),
    ],
)


@PRODUCT_LISTS
def test_row_stopped_from_a_finished_one_keeps_its_list(product_list):
    stopped = stopped_row_complete_from_base(row_complete_with_summary(product_list.result()))
    assert getattr(stopped.result, product_list.result_field) == product_list.value
    assert getattr(stopped.wire_payload, product_list.result_field) == product_list.wire


@PRODUCT_LISTS
def test_accelerated_rows_carry_their_segment_list(sample_turn, product_list):
    window, reported = TWO_SEGMENTS
    score = sample_turn.scores[0]
    without_lists = InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={})
    split = finished_row_complete(
        accelerated_split_orchestration(sample_turn, score),
        solved_segment(window, without_lists),
        solved_segment(reported, product_list.result()),
    )
    backfill = finished_row_complete(
        window_backfill_orchestration(sample_turn, score),
        solved_segment(window, product_list.result()),
    )
    for complete in (split, backfill):
        assert getattr(complete.result, product_list.result_field) == product_list.value
        assert getattr(complete.wire_payload, product_list.result_field) == product_list.wire


@PRODUCT_LISTS
def test_batch_backfill_row_carries_its_segment_list(sample_turn, monkeypatch, product_list):
    window, _reported = TWO_SEGMENTS
    solved = solved_segment(window, product_list.result())
    payload = batch_backfill_payload(monkeypatch, sample_turn, solved)
    assert product_list.entry_of(payload) == product_list.expected_entry


@PRODUCT_LISTS
def test_host_turn_target_keeps_the_list_in_storage_and_on_the_wire(sample_turn, product_list):
    window, _reported = TWO_SEGMENTS
    target = functional_host_turn_target_from_segment_payload(
        build_accelerated_segment_payload(
            solved_segment(window, product_list.result()), sample_turn
        )
    )
    stored = host_turn_functional_target_to_persistence_dict(target)
    assert product_list.entry_of(stored) == product_list.expected_entry
    restored = host_turn_functional_target_from_persistence_dict(stored)
    wire = host_turn_functional_target_to_wire_dict(restored)
    assert product_list.entry_of(wire) == product_list.expected_entry


@PRODUCT_LISTS
def test_batch_payload_keeps_the_list_in_a_complete_event(product_list):
    payload = inference_api_payload(product_list.result(), summary="exact", diagnostics={})
    assert product_list.entry_of(payload) == product_list.expected_entry
    complete = inference_api_payload_to_wire_complete(payload)
    assert product_list.entry_of(complete) == product_list.expected_entry
