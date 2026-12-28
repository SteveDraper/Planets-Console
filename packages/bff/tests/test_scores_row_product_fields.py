"""A row's donor and receiver fields from Core storage to the stream, BFF, and export."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import api
import pytest
from api.analytics.export_context import (
    backfill_earlier_turns_disabled,
    make_analytic_query_context,
)
from api.analytics.military_score_inference.arrival_assignment import (
    ArrivalAssignment,
    ArrivalRecord,
)
from api.analytics.military_score_inference.models import (
    InferenceResult,
    InferenceSolution,
    InferenceSolutionAction,
)
from api.analytics.military_score_inference.row_complete_factory import row_complete_with_summary
from api.analytics.military_score_inference.search_effort import RowSearchEffort, SearchEffortLevel
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    DepartureReceiver,
    DonorLedgerCoverage,
)
from api.analytics.options import TurnAnalyticsOptions
from api.serialization.inference_row_persistence import (
    persisted_inference_row_from_json,
    persisted_inference_row_to_json,
    wire_complete_from_persisted_row,
)
from api.serialization.turn import turn_info_from_json
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api.transport.inference_stream import inference_stored_row_event, stream_inference_ndjson
from api.transport.inference_stream_wire import row_complete_to_complete_wire_event
from api_test_support.export_chain_test_fixtures import fixed_turn_settings, scores_export_context
from bff.analytics.scores import inference_from_core, stamp_inference_stream_display_status
from bff.transport.inference_stream_responses import (
    InferenceStreamCompleteEvent,
    InferenceStreamStoredRowEvent,
)

TURN_SAMPLE = Path(api.__file__).parent / "storage/assets/turn_sample.json"


class _AdmitEveryWrite:
    @contextmanager
    def admitted(self) -> Iterator[None]:
        yield


_RECEIVERS = "departureReceivers"
_DONOR_LEDGERS = "donorLedgers"
_NAMED_ARRIVAL = InferenceSolution(
    objective_value=1,
    actions=(
        InferenceSolutionAction(
            action_id="acquired:warship:from:3",
            label="Acquired warship from player 3",
            count=1,
            counterparty_player_id=3,
            arrival=ArrivalAssignment(
                total_2x=500, records=(ArrivalRecord(record_id="given", total_2x=500),)
            ),
        ),
    ),
)


def _product_lists(payload: dict[str, object]) -> dict[str, object]:
    return {key: payload[key] for key in (_RECEIVERS, _DONOR_LEDGERS) if key in payload}


def _donor_records(payload: dict[str, object]) -> object:
    return payload["solutions"][0]["actions"][0]["donorRecords"]


@pytest.mark.parametrize(
    ("result_fields", "expected"),
    [
        pytest.param(
            {
                "departure_receivers": (
                    DepartureReceiver(
                        ship_class="warship", player_id=5, max_count=1, shared_total=1
                    ),
                ),
                "donor_ledgers": (
                    DonorLedgerCoverage(
                        player_id=3, status="partial", unpriced_warships=2, inferred_warships=1
                    ),
                ),
            },
            {
                _RECEIVERS: [
                    {"shipClass": "warship", "playerId": 5, "maxCount": 1, "sharedTotal": 1}
                ],
                _DONOR_LEDGERS: [
                    {
                        "playerId": 3,
                        "status": "partial",
                        "unpricedWarships": 2,
                        "inferredWarships": 1,
                    }
                ],
            },
            id="populated",
        ),
        pytest.param(
            {"departure_receivers": (), "donor_ledgers": ()},
            {_RECEIVERS: [], _DONOR_LEDGERS: []},
            id="empty",
        ),
        pytest.param({}, {}, id="absent"),
    ],
)
def test_product_fields_survive_storage_stream_bff_and_export(result_fields, expected) -> None:
    turn = turn_info_from_json(json.loads(TURN_SAMPLE.read_text()))
    game_id, perspective, host_turn = turn.game.id, turn.player.id, turn.settings.turn
    player_id = next(score.ownerid for score in turn.scores if score.ownerid != perspective)
    persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    complete = row_complete_with_summary(
        InferenceResult(
            status="exact", solutions=(_NAMED_ARRIVAL,), diagnostics={}, **result_fields
        )
    )
    persistence.persist_row_complete_guarded(
        complete,
        guard=_AdmitEveryWrite(),
        game_id=game_id,
        perspective=perspective,
        host_turn=host_turn,
        player_id=player_id,
        on_walk=False,
        search_effort=RowSearchEffort(SearchEffortLevel.BALANCED, is_cut_off=False),
        run_id="run",
        improves_stored_row=False,
    )

    row = persistence.get_row(game_id, perspective, host_turn, player_id)
    assert row is not None
    stored = persisted_inference_row_to_json(row)
    assert _product_lists(stored) == expected
    assert not {"departure_receivers", "donor_ledgers"} & stored.keys()
    replayed = wire_complete_from_persisted_row(persisted_inference_row_from_json(stored))

    donor_records = [{"recordId": "given", "total2x": 500}]
    core_events = [
        row_complete_to_complete_wire_event(complete),
        replayed,
        {**inference_stored_row_event(replayed), "evidenceGaps": []},
    ]
    streamed = [json.loads(line) for line in stream_inference_ndjson(lambda: iter(core_events))]
    events = list(stamp_inference_stream_display_status(iter(streamed)))
    documented_models = (
        InferenceStreamCompleteEvent,
        InferenceStreamCompleteEvent,
        InferenceStreamStoredRowEvent,
    )
    for event, documented in zip(events, documented_models, strict=True):
        assert _product_lists(event) == expected
        assert _donor_records(event) == donor_records
        parsed = documented.model_validate(event).model_dump(exclude_unset=True)
        assert _product_lists(parsed) == expected

    shaped = inference_from_core(replayed, player_id=player_id)
    assert _product_lists(shaped) == expected
    assert _donor_records(shaped) == donor_records

    donor_records_path = "$.solutions[0].actions[0].donorRecords"
    exported = (
        make_analytic_query_context(
            turn,
            TurnAnalyticsOptions(),
            game_id=game_id,
            perspective=perspective,
            load_turn={host_turn: turn}.get,
            export_services={
                "scores": scores_export_context(
                    fleet_persistence=None,
                    persistence=persistence,
                    turn_settings=fixed_turn_settings(turn.settings),
                )
            },
            read_backfill_earlier_turns=backfill_earlier_turns_disabled,
        )
        .query(
            "scores",
            [f"$.{_RECEIVERS}", f"$.{_DONOR_LEDGERS}", donor_records_path],
            {"player_id": player_id},
            force_inline_ensure=True,
        )
        .paths
    )
    assert exported[donor_records_path].value == donor_records
    for key in (_RECEIVERS, _DONOR_LEDGERS):
        if key in expected:
            assert exported[f"$.{key}"].value == expected[key]
        else:
            assert exported[f"$.{key}"].kind == "none"
