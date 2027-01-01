"""Absent-tolerant listing and deletion over any StorageBackend."""

from __future__ import annotations

import pytest
from api.errors import ValidationError
from api.storage.base import StorageBackend
from api.storage.memory_asset import MemoryAssetBackend
from api.storage.operations import (
    delete_if_present,
    list_int_segments,
    list_segments,
    read_json_fields,
)

TURNS = "games/7/1/turns"


@pytest.fixture
def storage() -> StorageBackend:
    return MemoryAssetBackend(initial={})


def test_list_segments_is_empty_when_prefix_is_absent(storage):
    assert list_segments(storage, TURNS) == []


def test_list_segments_returns_child_segments(storage):
    storage.put(f"{TURNS}/3", {})
    storage.put(f"{TURNS}/12", {})
    assert sorted(list_segments(storage, TURNS)) == ["12", "3"]


def test_list_segments_raises_for_unregistered_prefix(storage):
    with pytest.raises(ValidationError):
        list_segments(storage, "unregistered/prefix")


def test_list_int_segments_is_empty_when_prefix_is_absent(storage):
    assert list_int_segments(storage, TURNS) == []


def test_list_int_segments_ascend_numerically_and_skip_non_integer_segments(storage):
    storage.put("games/7/info", {})
    for host_turn in (12, 3, 100):
        storage.put(f"{TURNS}/{host_turn}", {})
    storage.put("games/7/analytics/scores", {})
    assert list_int_segments(storage, TURNS) == [3, 12, 100]
    assert list_int_segments(storage, "games/7") == [1]


def test_delete_if_present_reports_whether_a_document_was_deleted(storage):
    storage.put(f"{TURNS}/3", {"turn": 3})
    assert delete_if_present(storage, f"{TURNS}/3") is True
    assert list_segments(storage, TURNS) == []
    assert delete_if_present(storage, f"{TURNS}/3") is False


def test_read_json_fields_returns_only_the_named_fields(storage):
    storage.put(f"{TURNS}/3", {"turn": 3, "version": 1, "geometry": [1, 2]})
    assert read_json_fields(storage, f"{TURNS}/3", ("turn", "version")) == {
        "turn": 3,
        "version": 1,
    }


def test_read_json_fields_is_none_when_the_document_or_a_field_is_absent(storage):
    assert read_json_fields(storage, f"{TURNS}/3", ("turn",)) is None
    storage.put(f"{TURNS}/3", {"turn": 3})
    assert read_json_fields(storage, f"{TURNS}/3", ("turn", "version")) is None
