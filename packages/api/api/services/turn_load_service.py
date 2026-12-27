"""Turn document reads, enumeration, and Planets.nu ensure."""

from collections.abc import Callable

from api.concepts.accelerated_start_turns import turnless_latest_turn
from api.concepts.ship_id_holds import OpeningStarterEvidence, ShipIdCensus
from api.exceptions import (
    LoginCredentialsRequiredError,
    NotFoundError,
    PreHostTurnRejectedError,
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
from api.services.opening_turn_attempts import OpeningTurnAttempts
from api.services.stored_turn_info_reader import StoredTurnInfoReader, turn_store_key
from api.storage.base import StorageBackend
from api.transport.game_info_update import RefreshGameInfoParams


class TurnLoadService:
    """Load ``TurnInfo`` from storage or Planets.nu upstream.

    Stored turns decode through ``stored_turns``, which every turn write
    updates before the turn-stored hook runs. Stored checks and listings go through
    it too, so a superseded pre-host turn N reads as not stored.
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

    def is_turn_stored(self, game_id: int, perspective: int, turn_number: int) -> bool:
        """True when the turn is stored and not a superseded pre-host turn N."""
        return self._stored_turns.is_stored(game_id, perspective, turn_number)

    @staticmethod
    def _rst_turn_mismatch(
        turn: TurnInfo, game_id: int, turn_number: int, subject: str
    ) -> str | None:
        """Why ``turn`` is not turn ``turn_number`` of game ``game_id``, or None when it is.

        A turn is identified by ``settings.turn`` and ``game.id``. ``game.turn`` is the
        host turn, which trails ``settings.turn`` on turns played during accelerated
        start, so it is not compared. ``subject`` starts the message.
        """
        if turn.settings.turn != turn_number:
            return (
                f"{subject} settings.turn ({turn.settings.turn}) does not match "
                f"requested turn ({turn_number})."
            )
        if turn.game.id != game_id:
            return (
                f"{subject} game.id ({turn.game.id}) does not match requested game id ({game_id})."
            )
        return None

    def _store_turn_rst(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        rst: dict,
        *,
        turn: TurnInfo,
    ) -> None:
        """Store ``rst`` (decoded as ``turn``), then report the write to the turn-stored hook.

        A pre-host turn N of a game whose accelerated start has closed, by the stored
        game info at this moment, raises ``PreHostTurnRejectedError`` and is not stored.

        The storage put and the stored-turn reader's cache drops both finish
        before the hook runs, so the turn and its settings read current from
        inside the hook and from anything the hook starts: a dependency-chain
        fill that triggered the write never fetches the same turn again. The
        document is stored before any prior turn is read, so a prior that does
        not decode never blocks the store.
        """
        if self._stored_turns.is_superseded_document(game_id, turn_number, turn):
            raise PreHostTurnRejectedError(
                f"Turn {turn_number} of game {game_id} perspective {perspective} is the "
                "pre-host turn, superseded by the host-processed turn.",
                client_detail=f"Turn {turn_number} is a pre-host turn and cannot be used.",
            )
        self._storage.put(turn_store_key(game_id, perspective, turn_number), rst)
        self._stored_turns.record_turn_write(game_id, perspective, turn_number)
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
        mismatch = self._rst_turn_mismatch(turn, game_id, turn_number, "Loadall archive turn")
        if mismatch is not None:
            raise ValidationError(mismatch)
        self._store_turn_rst(game_id, perspective, turn_number, archive_turn.rst, turn=turn)
        return True

    def list_stored_turn_perspectives(self, game_id: int, turn_number: int) -> list[int]:
        """Return sorted perspective slots (0 or 1-based) with the turn visible in storage."""
        return self._stored_turns.list_stored_turn_perspectives(game_id, turn_number)

    def get_turn_info(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        return self._stored_turns.get_turn_info(game_id, perspective, turn_number)

    def ship_id_census(
        self, game_id: int, perspective: int, turn_number: int
    ) -> ShipIdCensus | None:
        """The visible stored turn's cached ship id census; None when not stored or hidden."""
        return self._stored_turns.ship_id_census(game_id, perspective, turn_number)

    def opening_starter_evidence(
        self, game_id: int, perspective: int
    ) -> OpeningStarterEvidence | None:
        """The shell's cached opening starter evidence; None when turn 1 is not stored."""
        return self._stored_turns.opening_starter_evidence(game_id, perspective)

    @property
    def opening_turn_attempts(self) -> OpeningTurnAttempts:
        """The stored-turn reader's record of best-effort opening-turn fetches."""
        return self._stored_turns.opening_turn_attempts

    def get_planet_from_turn(
        self, game_id: int, perspective: int, turn_number: int, planet_id: int
    ) -> Planet:
        turn = self.get_turn_info(game_id, perspective, turn_number)
        for planet in turn.planets:
            if planet.id == planet_id:
                return planet
        raise NotFoundError(
            f"No planet id {planet_id} in turn {turn_number} "
            f"(game {game_id}, perspective {perspective}).",
            client_detail=f"No planet id {planet_id} in turn {turn_number}.",
        )

    @staticmethod
    def _upstream_turn_for_load(turn_number: int, turnless_turn: int | None) -> int | None:
        """Map a requested turn to the value sent to Planets.nu loadturn.

        ``turnless_turn`` is the turn loadturn returns for this perspective when sent no
        ``turn`` (``turnless_latest_turn``), or None when the perspective always loads
        explicitly. Requesting that turn omits ``turn``: an explicit number for it fails
        upstream (the spectator's current turn, and a player's current accelerated-start
        turn). When stored game info is stale, the turnless load can return a newer turn
        than ``turn_number``, or a pre-host turn N the host has since replaced;
        ``_store_turnless_load`` then declines it and ``ensure_turn_loaded`` retries once
        with an explicit ``turn_number``, which succeeds for turns that are no longer
        current.
        """
        if turn_number == turnless_turn:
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

    def _store_loaded_turn(
        self, game_id: int, perspective: int, turn_number: int, rst: dict, turn: TurnInfo
    ) -> None:
        """Validate an upstream load as turn ``turn_number`` of ``game_id``, then store it."""
        mismatch = self._rst_turn_mismatch(turn, game_id, turn_number, "Load turn response")
        if mismatch is not None:
            raise UpstreamPlanetsError(mismatch)
        self._store_turn_rst(game_id, perspective, turn_number, rst, turn=turn)

    def _store_turnless_load(
        self, game_id: int, perspective: int, turn_number: int, rst: dict, turn: TurnInfo
    ) -> bool:
        """Store a turnless load as ``turn_number``; False when an explicit load must replace it.

        When stored game info is stale, a turnless load of ``game_id`` returns another
        turn, or the pre-host ``turn_number`` that the store guard rejects because the
        first full host ran after the load started. Either way the requested turn is no
        longer current, so an explicit load returns it. A load of another game fails
        validation.
        """
        if turn.game.id == game_id and turn.settings.turn != turn_number:
            return False
        try:
            self._store_loaded_turn(game_id, perspective, turn_number, rst, turn)
        except PreHostTurnRejectedError:
            return False
        return True

    def ensure_turn_loaded(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        params: RefreshGameInfoParams,
        planets: PlanetsNuClient,
    ) -> TurnInfo:
        """Return the normalized stored turn, fetching it from Planets.nu when missing.

        The turn is read back through the stored-turn reader after any fetch, so it
        is decoded and normalized like every other stored read. A game-info write
        that closes accelerated start between storing a pre-host turn N and the
        read-back raises ``NotFoundError``.
        """
        self.ensure_turn_stored(game_id, perspective, turn_number, params, planets)
        return self.get_turn_info(game_id, perspective, turn_number)

    def ensure_turn_stored(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        params: RefreshGameInfoParams,
        planets: PlanetsNuClient,
    ) -> bool:
        """Fetch the turn from Planets.nu via loadturn and store it when it is not stored.

        True when the turn was fetched and stored, False when it was already stored.
        Nothing is decoded back, so bulk loads pay one decode per turn.

        The perspective's turnless latest turn (``turnless_latest_turn``) is fetched
        without an explicit ``turn``, and every other turn explicitly. A turnless load
        that returns another turn, or a pre-host turn N the store guard rejects because
        the first full host ran after the load started, is retried once explicitly, and
        the explicit load is stored or rejected with no further retry. The
        fetched rst must be ``turn_number`` of ``game_id`` by ``settings.turn`` and
        ``game.id``. A superseded pre-host turn N reads as not stored, so it is fetched
        and overwritten.
        """
        if self.is_turn_stored(game_id, perspective, turn_number):
            return False

        if not params.username.strip():
            raise LoginCredentialsRequiredError(
                "Login name is required to load turn data when it is not already in storage."
            )

        game_info = self._games.get_game_info(game_id)
        player_id = GameService.player_id_for_perspective(game_info, perspective, game_id)
        upstream_turn = self._upstream_turn_for_load(
            turn_number, turnless_latest_turn(game_info, perspective)
        )

        api_key = self._credentials.ensure_api_key_for_user(
            params.username, params.password, planets
        )

        def load(upstream: int | None) -> tuple[dict, TurnInfo]:
            return self._load_turn_from_planets_upstream(
                game_id=game_id,
                player_id=player_id,
                upstream_turn=upstream,
                api_key=api_key,
                planets=planets,
                username=params.username,
            )

        rst, turn = load(upstream_turn)
        if upstream_turn is None:
            if self._store_turnless_load(game_id, perspective, turn_number, rst, turn):
                return True
            rst, turn = load(turn_number)
        self._store_loaded_turn(game_id, perspective, turn_number, rst, turn)
        return True

    def list_stored_turn_numbers(self, game_id: int, perspective: int) -> list[int]:
        """Return sorted turn numbers visible in storage for a perspective."""
        return self._stored_turns.list_stored_turn_numbers(game_id, perspective)
