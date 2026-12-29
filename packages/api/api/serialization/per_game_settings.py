"""Per-game settings: one stored choice per game, shared by every perspective."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from api.exceptions import NotFoundError, ValidationError
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL, SearchEffortLevel
from api.serialization.search_effort_level import search_effort_level_from_json
from api.storage.base import JSONValue, StorageBackend


@dataclass(frozen=True)
class PerGameSetting[T]:
    """How one per-game setting is keyed, defaulted, validated and stored.

    Each game has at most one document, ``{field: value}``, at
    ``games/{game_id}/{document_name}``. No method checks that the game exists.
    """

    document_name: str
    field: str
    default: T
    parse: Callable[[object], T]
    """Return the value for its JSON form or for itself; raise ``ValidationError`` for others."""
    to_json: Callable[[T], JSONValue]

    def store_key(self, game_id: int) -> str:
        """Storage path of this setting's one document for ``game_id``."""
        return f"games/{game_id}/{self.document_name}"

    def read(self, storage: StorageBackend, game_id: int) -> T:
        """Return the stored value, or the default when the game has no document.

        A malformed document raises ``ValidationError``; it never reads as the default.
        """
        try:
            document = storage.get(self.store_key(game_id))
        except NotFoundError:
            return self.default
        setting_name = self.document_name.replace("-", " ")
        if not isinstance(document, dict):
            raise ValidationError(
                f"Expected JSON object for {setting_name} for game {game_id}, "
                f"got {type(document).__name__}"
            )
        if set(document) != {self.field}:
            raise ValidationError(
                f"{setting_name.capitalize()} record must contain only {self.field}."
            )
        return self.parse(document[self.field])

    def write(self, storage: StorageBackend, game_id: int, value: T) -> T:
        """Store ``value`` for ``game_id`` and return it; a value of a wrong type is refused."""
        parsed = self.parse(value)
        storage.put(self.store_key(game_id), {self.field: self.to_json(parsed)})
        return parsed

    def reader(self, storage: StorageBackend) -> Callable[[int], T]:
        """Bind ``read`` to ``storage``; each call reads the value stored at that time."""
        return partial(self.read, storage)


def _backfill_earlier_turns_from_json(raw: object) -> bool:
    if not isinstance(raw, bool):
        raise ValidationError("backfillEarlierTurns must be a boolean.")
    return raw


BACKFILL_EARLIER_TURNS = PerGameSetting[bool](
    document_name="backfill-earlier-turns",
    field="backfillEarlierTurns",
    default=False,
    parse=_backfill_earlier_turns_from_json,
    to_json=bool,
)

SEARCH_EFFORT_LEVEL = PerGameSetting[SearchEffortLevel](
    document_name="search-effort-level",
    field="searchEffortLevel",
    default=DEFAULT_SEARCH_EFFORT_LEVEL,
    parse=partial(search_effort_level_from_json, label="searchEffortLevel"),
    to_json=lambda level: level.value,
)
