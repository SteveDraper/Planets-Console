"""Stored turn documents decoded into ``TurnInfo``, and each stored turn's settings.

``StoredTurnInfoReader`` owns the stored-decode path: it reads a turn document
from storage, backfills settings fields an older snapshot lacks from the
game's stored info, and goes through the process ``TurnInfo`` read-through
cache when one is wired. Upstream and archive turn payloads decode through the
same path before they are stored.

It also holds a bounded LRU of each stored turn's ``GameSettings``, so a
settings read on a hot path is a dict lookup once filled. The turn loader
reports every turn write through :meth:`StoredTurnInfoReader.record_turn_write`
before anything reacts to the write, which drops the turn's settings entry. A
turn that is not stored raises ``NotFoundError`` and is never cached.

The backfill defaults come from a bounded LRU of each game's stored settings.
Every write of a game's stored info is reported through
:meth:`StoredTurnInfoReader.record_game_info_write`, which drops that game's
defaults, decoded turns and turn settings, so nothing decoded with the old
defaults outlives the write.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from dacite.exceptions import DaciteError, MissingValueError

from api.analytics.persistence_paths import perspective_turns_prefix
from api.errors import NotFoundError, ValidationError
from api.lru_cache import ReadThroughLruCache
from api.models.game import GameSettings, TurnInfo
from api.serialization.codecs import dataclass_deserialization_detail
from api.serialization.turn import turn_info_from_json
from api.services.storage_json import require_dict
from api.storage.base import StorageBackend

# Settings for every turn of a few dozen shells (game, perspective); entries are small.
_SETTINGS_CACHE_MAXSIZE = 4096
# Stored game-info settings of the games in active use.
_SETTINGS_DEFAULTS_CACHE_MAXSIZE = 64

StoredTurnKey = tuple[int, int, int]  # (game_id, perspective, turn)


class TurnInfoReadThroughCache(Protocol):
    """Compute-plane TurnInfo LRU; storage stays JSONValue-only."""

    def get(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        load_turn: Callable[[int], TurnInfo | None],
    ) -> TurnInfo | None: ...

    def put(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        turn: TurnInfo,
    ) -> None: ...

    def drop(self, game_id: int, perspective: int, turn_number: int) -> None: ...

    def drop_game(self, game_id: int) -> None: ...


class TurnSettingsReader(Protocol):
    """The settings of one stored turn; a turn that is not stored raises ``NotFoundError``.

    Production passes :meth:`StoredTurnInfoReader.settings`.
    """

    def __call__(self, game_id: int, perspective: int, turn_number: int, /) -> GameSettings: ...


def turn_store_key(game_id: int, perspective: int, turn_number: int) -> str:
    """Storage key of one stored turn document."""
    return f"{perspective_turns_prefix(game_id, perspective)}/{turn_number}"


def _is_missing_settings_field(err: DaciteError) -> bool:
    if not isinstance(err, MissingValueError):
        return False
    path = err.field_path or ""
    return path == "settings" or path.startswith("settings.")


class StoredTurnInfoReader:
    """Decode stored turns, through the process ``TurnInfo`` cache, and cache their settings."""

    def __init__(
        self,
        storage: StorageBackend,
        turn_info_cache: Callable[[], TurnInfoReadThroughCache] | None = None,
    ) -> None:
        self._storage = storage
        self._turn_info_cache = turn_info_cache
        self._settings_defaults_by_game: ReadThroughLruCache[int, dict] = ReadThroughLruCache(
            _SETTINGS_DEFAULTS_CACHE_MAXSIZE
        )
        self._settings_by_turn: ReadThroughLruCache[StoredTurnKey, GameSettings] = (
            ReadThroughLruCache(_SETTINGS_CACHE_MAXSIZE)
        )

    def _read_through_turn_info_cache(self) -> TurnInfoReadThroughCache | None:
        """Return the live cache from the injected provider, or None."""
        source = self._turn_info_cache
        if source is None:
            return None
        return source()

    def _game_settings_defaults(self, game_id: int) -> dict | None:
        """Settings from stored game info, used to backfill historical turn snapshots.

        A game with no stored settings is not cached, so its first stored info
        is read on the next decode.
        """
        return self._settings_defaults_by_game.get_or_load(
            game_id, lambda: self._load_game_settings_defaults(game_id)
        )

    def _load_game_settings_defaults(self, game_id: int) -> dict | None:
        try:
            info = self._storage.get(f"games/{game_id}/info")
        except NotFoundError:
            return None
        if not isinstance(info, dict):
            return None
        settings = info.get("settings")
        return settings if isinstance(settings, dict) else None

    def deserialize_turn_json(self, game_id: int, data: dict, *, error_prefix: str) -> TurnInfo:
        """Decode one turn payload, backfilling missing settings from the game's stored info."""
        try:
            return turn_info_from_json(data)
        except DaciteError as first_err:
            if not _is_missing_settings_field(first_err):
                raise ValidationError(
                    dataclass_deserialization_detail(error_prefix, first_err)
                ) from first_err
            defaults = self._game_settings_defaults(game_id)
            if defaults is None:
                raise ValidationError(
                    dataclass_deserialization_detail(error_prefix, first_err)
                ) from first_err
            try:
                return turn_info_from_json(data, settings_defaults=defaults)
            except DaciteError as err:
                raise ValidationError(dataclass_deserialization_detail(error_prefix, err)) from err

    def _load_turn_info_from_storage(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> TurnInfo:
        data = self._storage.get(turn_store_key(game_id, perspective, turn_number))
        return self.deserialize_turn_json(
            game_id,
            require_dict(data, f"turn {turn_number} of game {game_id} perspective {perspective}"),
            error_prefix="Stored turn payload did not match the expected shape",
        )

    def get_turn_info(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        """One stored turn; a turn that is not stored raises ``NotFoundError``."""
        cache = self._read_through_turn_info_cache()
        if cache is None:
            return self._load_turn_info_from_storage(game_id, perspective, turn_number)

        def load(_turn_number: int) -> TurnInfo | None:
            return self._load_turn_info_from_storage(game_id, perspective, turn_number)

        turn = cache.get(game_id, perspective, turn_number, load_turn=load)
        if turn is None:
            raise RuntimeError(
                f"TurnInfo cache fill returned None for game {game_id} "
                f"perspective {perspective} turn {turn_number}"
            )
        return turn

    def settings(self, game_id: int, perspective: int, turn_number: int) -> GameSettings:
        """One stored turn's settings, cached until that turn is written again.

        A fill that overlaps any turn write is returned but not cached, so a
        decode of the replaced document never outlives the write's eviction.
        """
        return self._settings_by_turn.get_or_load(
            (game_id, perspective, turn_number),
            lambda: self.get_turn_info(game_id, perspective, turn_number).settings,
        )

    def record_turn_write(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        turn: TurnInfo | None,
    ) -> None:
        """Bring the caches up to date with a turn document just written to storage.

        The ``TurnInfo`` cache takes ``turn``, or forgets the turn when the
        write had no decoded turn. The turn's settings entry is dropped.
        """
        cache = self._read_through_turn_info_cache()
        if cache is not None:
            if turn is not None:
                cache.put(game_id, perspective, turn_number, turn)
            else:
                cache.drop(game_id, perspective, turn_number)
        self._settings_by_turn.drop((game_id, perspective, turn_number))

    def record_game_info_write(self, game_id: int) -> None:
        """Bring the caches up to date with the game's stored info just written.

        Drops the game's settings defaults first, then its decoded turns, then
        its turn settings: a fill that starts after a drop reads through the
        caches already dropped, and a fill that overlaps a drop is not cached.
        """
        self._settings_defaults_by_game.drop(game_id)
        cache = self._read_through_turn_info_cache()
        if cache is not None:
            cache.drop_game(game_id)
        self._settings_by_turn.drop_where(lambda key: key[0] == game_id)
