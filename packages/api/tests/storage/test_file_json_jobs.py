"""Large-document file-backend timing used by the console-package occupancy probe."""

from __future__ import annotations

import json

import pytest
from api.analytics.fleet.serialization import persisted_fleet_ledger_from_json
from api.storage.file_json_jobs import (
    LARGE_DOCUMENT_TARGET_BYTES,
    LARGE_DOCUMENT_TARGET_NODES,
    PROBE_TURN_KEY,
    json_node_count,
    open_probe_file_backend,
    synthetic_large_fleet_document,
    time_file_json_jobs,
    time_large_document_jobs,
)
from tests.file_storage_helpers import DEFAULT_DOCUMENT_CACHE_CAPS


def test_synthetic_large_fleet_document_meets_683364_size_floors():
    document = synthetic_large_fleet_document()
    encoded = json.dumps(document, separators=(",", ":")).encode("utf-8")
    ledgers = document["ledgers"]
    assert isinstance(ledgers, dict)
    assert len(ledgers) == 11
    assert len(encoded) >= LARGE_DOCUMENT_TARGET_BYTES
    assert json_node_count(document) >= LARGE_DOCUMENT_TARGET_NODES
    player_one = document["ledgers"]["1"]
    assert isinstance(player_one, dict)
    persisted = persisted_fleet_ledger_from_json(player_one)
    assert persisted.ledger.player_id == 1
    assert persisted.ledger.records


def test_open_probe_file_backend_is_storage_protocol(tmp_path):
    backend = open_probe_file_backend(tmp_path / "probe-backend", DEFAULT_DOCUMENT_CACHE_CAPS)
    backend.put("games/628580/info", {"name": "probe"})
    assert backend.get("games/628580/info") == {"name": "probe"}


def test_time_file_json_jobs_tiny_mix_counts(tmp_path):
    timing = time_file_json_jobs(
        tmp_path / "tiny",
        cache_caps=DEFAULT_DOCUMENT_CACHE_CAPS,
        job_count=3,
    )
    assert timing.job_count == 3
    assert timing.wall_seconds > 0.0
    assert timing.protocol_counts == {"get": 6, "list": 3, "put": 5}


def test_time_large_document_jobs_reports_each_operations_throughput_ratio(tmp_path):
    root = tmp_path / "large"
    document = synthetic_large_fleet_document(min_bytes=8_000, min_nodes=400)
    timing = time_large_document_jobs(
        root,
        cache_caps=DEFAULT_DOCUMENT_CACHE_CAPS,
        document=document,
        iterations=2,
        worker_count=8,
    )
    assert (root / f"{PROBE_TURN_KEY}/analytics/fleet/1.json").is_file()
    assert not (root / f"{PROBE_TURN_KEY}/analytics/fleet.json").exists()
    assert timing.encoded_bytes >= 8_000
    assert timing.node_count >= 400
    assert timing.player_count == 11
    assert timing.iterations == 2
    assert timing.worker_count == 8
    assert timing.json_loads_single_seconds > 0.0
    assert timing.deep_copy_single_seconds > 0.0
    assert timing.get_single_seconds > 0.0
    assert timing.put_single_seconds > 0.0
    for single_seconds, eight_wall_seconds, throughput_ratio in (
        (
            timing.json_loads_single_seconds,
            timing.json_loads_eight_wall_seconds,
            timing.json_loads_throughput_ratio,
        ),
        (
            timing.deep_copy_single_seconds,
            timing.deep_copy_eight_wall_seconds,
            timing.deep_copy_throughput_ratio,
        ),
        (timing.get_single_seconds, timing.get_eight_wall_seconds, timing.get_throughput_ratio),
        (timing.put_single_seconds, timing.put_eight_wall_seconds, timing.put_throughput_ratio),
    ):
        assert eight_wall_seconds > 0.0
        assert throughput_ratio == pytest.approx(
            timing.worker_count * single_seconds / eight_wall_seconds
        )
    wire = timing.to_probe_json()
    assert wire["encodedBytes"] == timing.encoded_bytes
    assert wire["getThroughputRatio"] == timing.get_throughput_ratio
