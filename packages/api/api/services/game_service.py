"""Game info reads and Planets.nu refresh."""

import threading
from collections.abc import Callable
from functools import partial

from dacite.exceptions import DaciteError

from api.callback_containment import run_contained
from api.concepts import accelerated_start_turns
from api.concepts.accelerated_start_turns import PerspectiveLatestTurn
from api.concepts.perspective import SPECTATOR_PERSPECTIVE
from api.exceptions import NotFoundError, ValidationError
from api.models.enums import GameStatus
from api.models.game import GameInfo
from api.models.game_info_operations import GameInfoUpdateOperation
from api.models.search_effort_level import SearchEffortLevel
from api.planets_nu import PlanetsNuClient
from api.serialization.codecs import dataclass_deserialization_detail
from api.serialization.game import game_info_from_json
from api.serialization.per_game_settings import BACKFILL_EARLIER_TURNS, SEARCH_EFFORT_LEVEL
from api.services.credential_service import CredentialService
from api.services.storage_json import require_dict
from api.services.stored_game_info import read_stored_game_info
from api.storage.base import StorageBackend
from api.storage.operations import list_segments
from api.transport.game_info_update import GameInfoUpdateRequest, RefreshGameInfoParams
from api.transport.sector_display import (
    sector_display_name_from_game_info,
    sector_display_name_from_stored_payload,
)

_sector_title_by_stored_game_id: dict[str, str | None] = {}


# (game_id, previous_or_None, refreshed) -- listeners decide feature-specific invalidation.
OnGameInfoRefreshed = Callable[[int, GameInfo | None, GameInfo], None]
# Fired when Backfill earlier turns transitions from off to on for one game.
# The listener must not block on the work it starts; its return value is ignored.
# The service catches and logs any ``Exception`` it raises, so a failing listener
# never fails the settings write.
OnBackfillEnabled = Callable[[int], object]


def clear_sector_title_cache() -> None:
    _sector_title_by_stored_game_id.clear()


class GameService:
    """Load and refresh ``GameInfo`` documents at ``games/{gameId}/info``."""

    def __init__(
        self,
        storage: StorageBackend,
        credentials: CredentialService | None = None,
        *,
        on_game_info_refreshed: OnGameInfoRefreshed | None = None,
        on_backfill_enabled: OnBackfillEnabled | None = None,
    ) -> None:
        self._storage = storage
        self._credentials = credentials or CredentialService(storage)
        self._on_game_info_refreshed = on_game_info_refreshed
        self._on_backfill_enabled = on_backfill_enabled
        # Serializes the read and the write of a Backfill earlier turns choice, so
        # exactly one concurrent writer through this service sees the off-to-on
        # transition. The process service stack holds the one writing instance.
        self._backfill_earlier_turns_write_lock = threading.Lock()

    @staticmethod
    def is_game_finished(info: GameInfo) -> bool:
        return info.game.status == GameStatus.FINISHED

    @staticmethod
    def perspective_for_username_or_none(info: GameInfo, username: str) -> int | None:
        """1-based perspective slot for a player username, or None when not in the game."""
        needle = username.strip().lower()
        if not needle:
            return None
        for index, player in enumerate(info.players):
            if player.username.strip().lower() == needle:
                return index + 1
        return None

    @staticmethod
    def perspective_for_username(info: GameInfo, username: str, game_id: int) -> int:
        """1-based perspective slot for a player username; raises if not in the game."""
        if not username.strip():
            raise ValidationError("username is required to resolve the player perspective.")
        slot = GameService.perspective_for_username_or_none(info, username)
        if slot is None:
            raise ValidationError(f"Login {username!r} is not a player in game {game_id}.")
        return slot

    @staticmethod
    def _require_perspective(info: GameInfo, perspective: int, game_id: int) -> None:
        if perspective < SPECTATOR_PERSPECTIVE or perspective > len(info.players):
            raise ValidationError(
                f"Invalid perspective {perspective} for game {game_id} "
                "(check game info players list).",
                client_detail="This viewpoint is not in the game.",
            )

    @staticmethod
    def player_id_for_perspective(info: GameInfo, perspective: int, game_id: int) -> int:
        GameService._require_perspective(info, perspective, game_id)
        if perspective == SPECTATOR_PERSPECTIVE:
            return 0
        return info.players[perspective - 1].id

    @staticmethod
    def latest_turns_by_perspective(info: GameInfo) -> tuple[PerspectiveLatestTurn, ...]:
        """The latest loadable turn of the spectator and every player slot, in slot order.

        A player's latest turn is its own ``players[].turn`` while accelerated start is
        open, else ``game.turn``; the spectator's is always ``game.turn``.
        """
        return accelerated_start_turns.latest_turns_by_perspective(info)

    @staticmethod
    def latest_turn_for_perspective(info: GameInfo, perspective: int, game_id: int) -> int:
        """The latest loadable turn of one perspective; raises for a slot not in the game."""
        GameService._require_perspective(info, perspective, game_id)
        return accelerated_start_turns.latest_turns_by_perspective(info)[perspective].turn

    @staticmethod
    def perspective_for_player_id(info: GameInfo, player_id: int, game_id: int) -> int:
        """1-based perspective slot for a player id; raises if not in the game."""
        for index, player in enumerate(info.players):
            if player.id == player_id:
                return index + 1
        raise ValidationError(
            f"Player id {player_id} is not in game {game_id}.",
            client_detail="This player is not in the game.",
        )

    @staticmethod
    def _validate_refreshed_game_info_has_current_turn(info: GameInfo) -> None:
        if info.game.turn != info.settings.turn:
            raise ValidationError(
                "Refreshed game info has inconsistent game.turn and settings.turn."
            )

    def update_game_info(
        self, game_id: int, body: GameInfoUpdateRequest, planets: PlanetsNuClient
    ) -> GameInfo:
        if body.operation != GameInfoUpdateOperation.REFRESH:
            raise ValidationError(f"Unsupported operation: {body.operation!r}")
        params = RefreshGameInfoParams.model_validate(body.params)
        return self.refresh_game_info(game_id, params, planets)

    def refresh_game_info(
        self, game_id: int, params: RefreshGameInfoParams, planets: PlanetsNuClient
    ) -> GameInfo:
        if not params.username.strip():
            raise ValidationError("username is required to refresh game info.")
        self._credentials.ensure_api_key_for_user(params.username, params.password, planets)

        previous: GameInfo | None = None
        try:
            previous = self.get_game_info(game_id)
        except NotFoundError:
            previous = None

        remote = planets.load_game_info(game_id)
        try:
            info = game_info_from_json(require_dict(remote, f"game info {game_id}"))
        except DaciteError as err:
            raise ValidationError(
                dataclass_deserialization_detail(
                    "Loaded game info payload did not match the expected shape", err
                )
            ) from err

        if info.game.id != game_id:
            raise ValidationError("Loaded game info does not match the requested game id.")

        self._validate_refreshed_game_info_has_current_turn(info)

        store_key = f"games/{game_id}/info"
        self._storage.put(store_key, remote)
        self.remember_sector_title_for_game(game_id, info)
        if self._on_game_info_refreshed is not None:
            self._on_game_info_refreshed(game_id, previous, info)
        return info

    def remember_sector_title_for_game(self, game_id: int, info: GameInfo) -> None:
        title = sector_display_name_from_game_info(info)
        _sector_title_by_stored_game_id[str(game_id)] = title

    def list_stored_games(self) -> dict[str, list[dict[str, str]]]:
        """Stored game ids with optional sector titles (cache or stored info)."""
        games: list[dict[str, str]] = []
        for child in list_segments(self._storage, "games"):
            game_id = str(child)
            entry: dict[str, str] = {"id": game_id}
            sector = self._resolved_sector_title_for_listed_game(game_id)
            if sector is not None:
                entry["sectorName"] = sector
            games.append(entry)
        return {"games": games}

    def _resolved_sector_title_for_listed_game(self, game_id: str) -> str | None:
        cached = _sector_title_by_stored_game_id.get(game_id)
        if cached is not None or game_id in _sector_title_by_stored_game_id:
            return cached

        try:
            raw = self._storage.get(f"games/{game_id}/info")
        except NotFoundError:
            title = None
        else:
            title = sector_display_name_from_stored_payload(raw)

        _sector_title_by_stored_game_id[game_id] = title
        return title

    def get_game_info(self, game_id: int) -> GameInfo:
        return read_stored_game_info(self._storage, game_id)

    def get_backfill_earlier_turns(self, game_id: int) -> bool:
        """Return the game-wide Backfill earlier turns choice.

        A stored game with no setting record is off. A game id with no stored
        GameInfo raises the same ``NotFoundError`` as ``get_game_info``. This
        read does not submit a walk.
        """
        self.get_game_info(game_id)
        return BACKFILL_EARLIER_TURNS.read(self._storage, game_id)

    def set_backfill_earlier_turns(self, game_id: int, enabled: bool) -> bool:
        """Store one Backfill earlier turns choice for ``game_id``.

        The Settings checkbox is the only writer. The value is shared by every
        perspective of the game. Turning the setting from off to on re-admits
        the live fleet and scoreboard rows of this game as a fresh connect
        would admit them (``submit_on_walks_for_live_streams``), and returns
        without waiting for the re-admits. The stored value is the
        outcome of the call: a listener that raises is logged with the game id
        and the call still returns ``enabled``. Turning it off leaves an
        accepted walk running.
        """
        BACKFILL_EARLIER_TURNS.parse(enabled)
        self.get_game_info(game_id)
        with self._backfill_earlier_turns_write_lock:
            was_enabled = BACKFILL_EARLIER_TURNS.read(self._storage, game_id)
            BACKFILL_EARLIER_TURNS.write(self._storage, game_id, enabled)
        if enabled and not was_enabled and self._on_backfill_enabled is not None:
            run_contained(
                partial(self._on_backfill_enabled, game_id), "Backfill earlier turns listener"
            )
        return enabled

    def get_search_effort_level(self, game_id: int) -> SearchEffortLevel:
        """Return the game-wide search effort level.

        A stored game with no setting record reads as the default level. A game id
        with no stored GameInfo raises the same ``NotFoundError`` as ``get_game_info``.
        """
        self.get_game_info(game_id)
        return SEARCH_EFFORT_LEVEL.read(self._storage, game_id)

    def set_search_effort_level(self, game_id: int, level: SearchEffortLevel) -> SearchEffortLevel:
        """Store one search effort level for ``game_id``, shared by every perspective.

        Scoreboard streams opened and rows ensured from now on use it. The call
        starts no work and changes no open stream. It does not read the old record,
        so it also replaces an unreadable one, and the last of two writers wins.
        """
        self.get_game_info(game_id)
        return SEARCH_EFFORT_LEVEL.write(self._storage, game_id, level)
