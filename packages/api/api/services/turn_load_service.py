"""Turn document reads, enumeration, and Planets.nu ensure."""

from collections.abc import Callable

from api.analytics.persistence_paths import game_storage_prefix, perspective_turns_prefix
from api.errors import (
    LoginCredentialsRequiredError,
    NotFoundError,
    UpstreamPlanetsError,
    ValidationError,
)
from api.models.game import TurnInfo
from api.models.planet import Planet
from api.models.turn_write import TurnWrite
from api.planets_nu import PlanetsNuClient
from api.services.credential_service import CredentialService
from api.services.game_service import GameService
from api.services.load_all_archive import ArchiveTurnFile
from api.services.stored_turn_info_reader import StoredTurnInfoReader, turn_store_key
from api.storage.base import StorageBackend
from api.storage.operations import list_int_segments, list_segments
from api.transport.game_info_update import RefreshGameInfoParams


class TurnLoadService:
    """Load ``TurnInfo`` from storage or Planets.nu upstream.

    Stored turns decode through ``stored_turns``, which every turn write
    updates before the turn-stored hook runs.
    """

    def __init__(
        self,
        storage: StorageBackend,
        credentials: CredentialService,
        games: GameService,
        *,
        stored_turns: StoredTurnInfoReader,
        on_turn_stored: Callable[[TurnWrite], None] | None = None,
    ) -> None:
        self._storage = storage
        self._credentials = credentials
        self._games = games
        self._stored_turns = stored_turns
        self._on_turn_stored = on_turn_stored

    def deserialize_archive_turn_rst(self, game_id: int, rst: dict) -> TurnInfo:
        """Deserialize and validate a loadall archive turn rst before storage."""
        return self._stored_turns.deserialize_turn_json(
            game_id,
            rst,
            error_prefix="Loadall archive turn rst payload did not match the expected shape",
        )

    turn_store_key = staticmethod(turn_store_key)

    def is_turn_stored(self, game_id: int, perspective: int, turn_number: int) -> bool:
        try:
            self._storage.get(self.turn_store_key(game_id, perspective, turn_number))
            return True
        except NotFoundError:
            return False

    @staticmethod
    def _validate_archive_turn_matches_file(
        game_id: int,
        perspective: int,
        turn_number: int,
        turn: TurnInfo,
    ) -> None:
        if turn.settings.turn != turn_number:
            raise ValidationError(
                f"Loadall archive turn settings.turn ({turn.settings.turn}) does not match "
                f"archive file turn ({turn_number})."
            )
        if turn.game.id != game_id:
            raise ValidationError(
                f"Loadall archive turn game.id ({turn.game.id}) does not match "
                f"requested game id ({game_id})."
            )

    @staticmethod
    def _validate_turn_loaded_matches_request(
        game_id: int,
        turn_number: int,
        turn: TurnInfo,
    ) -> None:
        if turn.settings.turn != turn_number:
            raise UpstreamPlanetsError(
                f"Load turn response settings.turn ({turn.settings.turn}) does not match "
                f"requested turn ({turn_number})."
            )
        if turn.game.id != game_id:
            raise UpstreamPlanetsError(
                f"Load turn response game.id ({turn.game.id}) does not match "
                f"requested game id ({game_id})."
            )
        if turn.game.turn != turn_number:
            raise UpstreamPlanetsError(
                f"Load turn response game.turn ({turn.game.turn}) does not match "
                f"requested turn ({turn_number})."
            )

    def _store_turn_rst(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        rst: dict,
        *,
        turn: TurnInfo | None = None,
    ) -> None:
        """Store ``rst`` as the turn, then report the write to the turn-stored hook.

        The storage put and the stored-turn reader's cache update both finish
        before the hook runs, so the turn and its settings are current from
        inside the hook and from anything the hook starts: a dependency-chain
        fill that triggered the write never fetches the same turn again.
        """
        self._storage.put(self.turn_store_key(game_id, perspective, turn_number), rst)
        self._stored_turns.record_turn_write(game_id, perspective, turn_number, turn)
        if self._on_turn_stored is not None:
            self._on_turn_stored(
                TurnWrite(game_id=game_id, perspective=perspective, turn_number=turn_number)
            )

    def store_archive_turn_if_missing(
        self,
        game_id: int,
        archive_turn: ArchiveTurnFile,
    ) -> bool:
        """Deserialize, validate, and store one loadall archive turn when missing."""
        perspective = archive_turn.player_slot
        turn_number = archive_turn.turn_number
        if turn_number < 1:
            return False
        if self.is_turn_stored(game_id, perspective, turn_number):
            return False
        turn = self.deserialize_archive_turn_rst(game_id, archive_turn.rst)
        self._validate_archive_turn_matches_file(game_id, perspective, turn_number, turn)
        self._store_turn_rst(game_id, perspective, turn_number, archive_turn.rst, turn=turn)
        return True

    def list_stored_turn_perspectives(self, game_id: int, turn_number: int) -> list[int]:
        """Return sorted perspective slots (0 or 1-based) with turn data already in storage."""
        turn_label = str(turn_number)
        return [
            perspective
            for perspective in list_int_segments(self._storage, game_storage_prefix(game_id))
            if turn_label
            in list_segments(self._storage, perspective_turns_prefix(game_id, perspective))
        ]

    def get_turn_info(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        return self._stored_turns.get_turn_info(game_id, perspective, turn_number)

    def get_planet_from_turn(
        self, game_id: int, perspective: int, turn_number: int, planet_id: int
    ) -> Planet:
        turn = self.get_turn_info(game_id, perspective, turn_number)
        for planet in turn.planets:
            if planet.id == planet_id:
                return planet
        raise NotFoundError(
            f"No planet id {planet_id} in turn {turn_number} "
            f"(game {game_id}, perspective {perspective})."
        )

    @staticmethod
    def _upstream_turn_for_load(
        perspective: int, turn_number: int, current_turn: int
    ) -> int | None:
        """Map a requested turn to the value sent to Planets.nu loadturn.

        Spectator (perspective 0) on the current turn must omit ``turn`` from the upstream
        request; ``playerid=0`` with an explicit current-turn number fails upstream with a
        server error, but omitting ``turn`` returns the latest turn. When stored game info is
        stale, that latest turn may not match ``turn_number``; ``ensure_turn_loaded`` then
        retries once with an explicit ``turn_number`` (which succeeds for historical turns).
        """
        if perspective == 0 and turn_number == current_turn:
            return None
        return turn_number

    def _load_turn_from_planets_upstream(
        self,
        *,
        game_id: int,
        player_id: int,
        upstream_turn: int | None,
        api_key: str,
        planets: PlanetsNuClient,
        username: str,
    ) -> tuple[dict, TurnInfo]:
        """Fetch one turn from Planets.nu and deserialize it."""
        remote = planets.load_turn(
            game_id=game_id,
            turn=upstream_turn,
            player_id=player_id,
            api_key=api_key,
        )
        if not remote.get("success"):
            detail = remote.get("error") or remote.get("message") or "Load turn was not successful."
            detail_text = str(detail)
            if self._credentials.invalidate_if_auth_failure(username, detail_text):
                raise LoginCredentialsRequiredError(
                    "Stored account API key was rejected; login credentials are required."
                )
            raise UpstreamPlanetsError(detail_text)
        rst = remote.get("rst")
        if not isinstance(rst, dict):
            raise UpstreamPlanetsError(
                "Planets.nu loadturn response did not include an rst object."
            )
        turn = self._stored_turns.deserialize_turn_json(
            game_id,
            rst,
            error_prefix="Load turn rst payload did not match the expected shape",
        )
        return rst, turn

    @staticmethod
    def _should_retry_spectator_turnless_with_explicit_turn(
        upstream_turn: int | None,
        game_id: int,
        turn_number: int,
        turn: TurnInfo,
    ) -> bool:
        if upstream_turn is not None:
            return False
        if turn.game.id != game_id:
            return False
        return turn.settings.turn != turn_number or turn.game.turn != turn_number

    def ensure_turn_loaded(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        params: RefreshGameInfoParams,
        planets: PlanetsNuClient,
    ) -> TurnInfo:
        """Return turn data from storage, fetching from Planets.nu via loadturn when missing."""
        if self.is_turn_stored(game_id, perspective, turn_number):
            return self.get_turn_info(game_id, perspective, turn_number)

        if not params.username.strip():
            raise LoginCredentialsRequiredError(
                "Login name is required to load turn data when it is not already in storage."
            )

        game_info = self._games.get_game_info(game_id)
        player_id = GameService.player_id_for_perspective(game_info, perspective, game_id)
        upstream_turn = self._upstream_turn_for_load(perspective, turn_number, game_info.game.turn)

        api_key = self._credentials.ensure_api_key_for_user(
            params.username, params.password, planets
        )

        rst, turn = self._load_turn_from_planets_upstream(
            game_id=game_id,
            player_id=player_id,
            upstream_turn=upstream_turn,
            api_key=api_key,
            planets=planets,
            username=params.username,
        )
        if self._should_retry_spectator_turnless_with_explicit_turn(
            upstream_turn, game_id, turn_number, turn
        ):
            rst, turn = self._load_turn_from_planets_upstream(
                game_id=game_id,
                player_id=player_id,
                upstream_turn=turn_number,
                api_key=api_key,
                planets=planets,
                username=params.username,
            )

        self._validate_turn_loaded_matches_request(game_id, turn_number, turn)

        self._store_turn_rst(game_id, perspective, turn_number, rst, turn=turn)
        return turn

    def list_stored_turn_numbers(self, game_id: int, perspective: int) -> list[int]:
        """Return sorted turn numbers already stored for a perspective."""
        return [
            turn_number
            for turn_number in list_int_segments(
                self._storage, perspective_turns_prefix(game_id, perspective)
            )
            if turn_number >= 1
        ]
