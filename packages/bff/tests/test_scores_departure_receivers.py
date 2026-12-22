"""A row's possible departure receivers from Core storage to the stream, BFF, and export."""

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
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.row_complete_factory import row_complete_with_summary
from api.analytics.military_score_inference.uncharacterized_roster_types import DepartureReceiver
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


def _receivers_entry(payload: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in payload.items() if key == "departureReceivers"}


@pytest.mark.parametrize(
    ("receivers", "expected"),
    [
        pytest.param(
            (DepartureReceiver(ship_class="warship", player_id=5, max_count=1, shared_total=1),),
            {
                "departureReceivers": [
                    {"shipClass": "warship", "playerId": 5, "maxCount": 1, "sharedTotal": 1}
                ]
            },
            id="populated",
        ),
        pytest.param((), {"departureReceivers": []}, id="none found"),
        pytest.param(None, {}, id="not recorded"),
    ],
)
def test_receivers_survive_storage_stream_bff_and_export(receivers, expected) -> None:
    turn = turn_info_from_json(json.loads(TURN_SAMPLE.read_text()))
    game_id, perspective, host_turn = turn.game.id, turn.player.id, turn.settings.turn
    player_id = next(score.ownerid for score in turn.scores if score.ownerid != perspective)
    persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    complete = row_complete_with_summary(
        InferenceResult(status="exact", solutions=(), diagnostics={}, departure_receivers=receivers)
    )
    persistence.persist_row_complete_guarded(
        complete,
        guard=_AdmitEveryWrite(),
        game_id=game_id,
        perspective=perspective,
        host_turn=host_turn,
        player_id=player_id,
        on_walk=False,
    )

    row = persistence.get_row(game_id, perspective, host_turn, player_id)
    assert row is not None
    stored = persisted_inference_row_to_json(row)
    assert _receivers_entry(stored) == expected
    assert "departure_receivers" not in stored
    replayed = wire_complete_from_persisted_row(persisted_inference_row_from_json(stored))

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
        assert _receivers_entry(event) == expected
        parsed = documented.model_validate(event).model_dump(exclude_unset=True)
        assert _receivers_entry(parsed) == expected

    assert _receivers_entry(inference_from_core(replayed, player_id=player_id)) == expected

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
            ["$.departureReceivers"],
            {"player_id": player_id},
            force_inline_ensure=True,
        )
        .paths["$.departureReceivers"]
    )
    if receivers is None:
        assert exported.kind == "none"
    else:
        assert exported.value == expected["departureReceivers"]
