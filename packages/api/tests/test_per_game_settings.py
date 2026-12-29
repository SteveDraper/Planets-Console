"""PerGameSetting: one stored choice per game, with its default and validation."""

from enum import StrEnum

import pytest
from api.exceptions import NotFoundError, ValidationError
from api.serialization.per_game_settings import (
    BACKFILL_EARLIER_TURNS,
    SEARCH_EFFORT_LEVEL,
    PerGameSetting,
)
from api.storage.memory_asset import MemoryAssetBackend

_GAME_ID = 628580
_OTHER_GAME_ID = 628581


class _MapColour(StrEnum):
    RED = "red"
    BLUE = "blue"


def _map_colour_from_json(raw: object) -> _MapColour:
    try:
        return _MapColour(raw)
    except ValueError:
        raise ValidationError("mapColour must be red or blue.") from None


# The store accepts registered paths only, so this setting borrows a registered document name.
_MAP_COLOUR = PerGameSetting(
    document_name="backfill-earlier-turns",
    field="mapColour",
    default=_MapColour.BLUE,
    parse=_map_colour_from_json,
    to_json=lambda colour: colour.value,
)


@pytest.fixture
def storage():
    return MemoryAssetBackend(initial={})


def test_missing_document_reads_as_the_default_and_creates_none(storage):
    assert _MAP_COLOUR.read(storage, _GAME_ID) is _MapColour.BLUE
    with pytest.raises(NotFoundError):
        storage.get(_MAP_COLOUR.store_key(_GAME_ID))


def test_written_value_reads_back_for_its_own_game_only(storage):
    assert _MAP_COLOUR.write(storage, _GAME_ID, _MapColour.RED) is _MapColour.RED
    assert storage.get(f"games/{_GAME_ID}/backfill-earlier-turns") == {"mapColour": "red"}
    assert _MAP_COLOUR.read(storage, _GAME_ID) is _MapColour.RED
    assert _MAP_COLOUR.read(storage, _OTHER_GAME_ID) is _MapColour.BLUE


def test_reader_follows_later_writes(storage):
    read_map_colour = _MAP_COLOUR.reader(storage)
    assert read_map_colour(_GAME_ID) is _MapColour.BLUE
    _MAP_COLOUR.write(storage, _GAME_ID, _MapColour.RED)
    assert read_map_colour(_GAME_ID) is _MapColour.RED


def test_wrong_value_is_refused_on_write_and_keeps_the_stored_one(storage):
    _MAP_COLOUR.write(storage, _GAME_ID, _MapColour.RED)
    with pytest.raises(ValidationError, match="mapColour must be red or blue"):
        _MAP_COLOUR.write(storage, _GAME_ID, "green")  # type: ignore[arg-type]
    assert _MAP_COLOUR.read(storage, _GAME_ID) is _MapColour.RED


@pytest.mark.parametrize(
    ("setting", "document", "message"),
    [
        (
            BACKFILL_EARLIER_TURNS,
            ["on"],
            f"Expected JSON object for backfill earlier turns for game {_GAME_ID}, got list",
        ),
        (
            BACKFILL_EARLIER_TURNS,
            None,
            f"Expected JSON object for backfill earlier turns for game {_GAME_ID}, got NoneType",
        ),
        (
            BACKFILL_EARLIER_TURNS,
            {},
            "Backfill earlier turns record must contain only backfillEarlierTurns.",
        ),
        (
            BACKFILL_EARLIER_TURNS,
            {"backfillEarlierTurns": True, "walkProgress": 1},
            "Backfill earlier turns record must contain only backfillEarlierTurns.",
        ),
        (
            BACKFILL_EARLIER_TURNS,
            {"backfillEarlierTurns": 1},
            "backfillEarlierTurns must be a boolean.",
        ),
        (
            SEARCH_EFFORT_LEVEL,
            "fast",
            f"Expected JSON object for search effort level for game {_GAME_ID}, got str",
        ),
        (
            SEARCH_EFFORT_LEVEL,
            {"searchEffortLevel": "fast", "isCutOff": True},
            "Search effort level record must contain only searchEffortLevel.",
        ),
        (
            SEARCH_EFFORT_LEVEL,
            {"searchEffortLevel": "extreme"},
            "searchEffortLevel is not a search effort level: 'extreme'",
        ),
        (
            SEARCH_EFFORT_LEVEL,
            {"searchEffortLevel": ["fast"]},
            "searchEffortLevel is not a search effort level: ['fast']",
        ),
    ],
    ids=[
        "backfill list",
        "backfill null",
        "backfill no field",
        "backfill extra field",
        "backfill wrong type",
        "level bare string",
        "level extra field",
        "level unknown",
        "level wrong type",
    ],
)
def test_malformed_document_is_rejected_by_name(storage, setting, document, message):
    storage.put(setting.store_key(_GAME_ID), document)
    with pytest.raises(ValidationError) as rejected:
        setting.read(storage, _GAME_ID)
    assert str(rejected.value) == message
