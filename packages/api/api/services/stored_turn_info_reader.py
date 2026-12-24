"""Stored turn documents decoded into ``TurnInfo``, and each stored turn's settings.

``StoredTurnInfoReader`` owns the stored-decode path: it reads a turn document
from storage, backfills settings fields an older snapshot lacks from the
game's stored info, and goes through the process ``TurnInfo`` read-through
cache when one is wired. It holds the only handle to that cache and fills it
only with its own decode, through ``get_or_fill``. Upstream and archive turn
payloads decode through the same path before they are stored.

Stored turns are read in two layers:

- **Unchecked decode** feeds a bounded LRU of each stored turn's
  ``StoredTurnHeader`` (settings and host turn) and so every settings read. It
  reuses a cached ``TurnInfo`` but never fills that cache.
- **Checked visible fill** (``get_turn_info``) is the only path that fills the
  ``TurnInfo`` cache. A **superseded pre-host turn** -- a pre-host document at
  turn N of a game whose accelerated start has closed -- raises ``NotFoundError``
  there, reads as not stored, and is left out of the listings, so every load
  path refetches it and the next ensure overwrites it. Its settings stay
  readable, so a stored analytic row at N always has readable settings.

Whether a game's accelerated start has closed comes from a per-game
``AcceleratedStartFacts`` LRU over the game's decoded stored info. It is read
only for a pre-host document at turn N. Stored checks and listings take N from
the raw stored settings, so only turn N decodes its document and the game info:
a game without accelerated start never decodes its info on a turn read, and a
stored info that does not decode affects only reads of turn N.

Every decode that ``get_turn_info`` returns is **normalized**: a board that omits its
scoreboard change columns has them derived from the raw stored prior turn
(``normalize_scoreboard``), so the ``TurnInfo`` cache holds only normalized turns.
The prior is read raw and never installed; a prior that is not stored leaves the
rows ``UNKNOWN``, and a stored prior that does not decode raises.

The turn loader reports every turn write through
:meth:`StoredTurnInfoReader.record_turn_write` before anything reacts to the
write. The write only drops: the written turn, its header entry, and the next
turn, whose normalization may have read the written one. The next read decodes
afresh, and a fill that overlaps the drop is not cached. A turn that is not
stored raises ``NotFoundError`` and is never cached.

Two compact facts derived from visible stored turns are cached apart from the
``TurnInfo`` cache: each turn's ``ShipIdCensus`` and each shell's
``OpeningStarterEvidence`` (from its turn 1). Their fills reuse a cached
``TurnInfo`` or else decode without normalizing (a census reads only the turn's
own totals and ships), and install nothing in the ``TurnInfo`` cache, so a scan
over many earlier turns does not evict the turns in active use. A turn write
drops that turn's census, and the shell's evidence when the turn is turn 1.

The reader also owns the process's ``OpeningTurnAttempts``: the failed and
in-flight best-effort fetches of each shell's turn 1.

The backfill defaults come from a bounded LRU of each game's stored settings.
Every write of a game's stored info is reported through
:meth:`StoredTurnInfoReader.record_game_info_write`, which drops that game's
defaults, accelerated-start facts, decoded turns, censuses, opening evidence and
turn headers, so nothing derived from the old info outlives the write, and the
game's failed opening-turn fetches, so the next submit tries again.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Protocol

from dacite.exceptions import DaciteError, MissingValueError

from api.analytics.persistence_paths import game_storage_prefix, perspective_turns_prefix
from api.analytics.turn_roster import iter_turn_players
from api.concepts.accelerated_scoreboard import (
    is_first_reliable_scoreboard_turn,
    prior_chain_turn,
)
from api.concepts.accelerated_start_turns import (
    StoredTurnHeader,
    supersedable_pre_host_turn,
    superseded_pre_host_turn,
)
from api.concepts.scoreboard_deltas import board_depends_on_prior, normalize_scoreboard
from api.concepts.ship_id_holds import (
    OPENING_TURN,
    OpeningStarterEvidence,
    ShipIdCensus,
    opening_starter_evidence_lookup,
    ship_id_census_lookup,
)
from api.exceptions import (
    CoreAPIError,
    NotFoundError,
    ValidationError,
    turn_not_stored_client_detail,
)
from api.lru_cache import ReadThroughLruCache
from api.models.game import GameSettings, TurnInfo
from api.serialization.codecs import dataclass_deserialization_detail
from api.serialization.turn import turn_info_from_json
from api.services.opening_turn_attempts import OpeningTurnAttempts
from api.services.storage_json import require_dict
from api.services.stored_game_info import read_stored_game_info
from api.storage.base import StorageBackend
from api.storage.operations import list_int_segments, list_segments

# Headers of every turn of a few dozen shells (game, perspective); entries are small.
_HEADER_CACHE_MAXSIZE = 4096
# Stored game-info settings, and accelerated-start facts, of the games in active use.
_GAME_CACHE_MAXSIZE = 64
# Ship id censuses of every turn of a few dozen shells; about 5 KB each at id 1235.
_CENSUS_CACHE_MAXSIZE = 4096
# Opening starter evidence of the shells (game, perspective) in active use.
_SHELL_CACHE_MAXSIZE = 256

StoredTurnKey = tuple[int, int, int]  # (game_id, perspective, turn)
ShellKey = tuple[int, int]  # (game_id, perspective)


class TurnInfoReadThroughCache(Protocol):
    """Decoded-turn LRU this reader alone fills; storage stays JSONValue-only."""

    def get_or_fill(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        fill: Callable[[], TurnInfo],
    ) -> TurnInfo: ...

    def peek(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo | None: ...

    def drop(self, game_id: int, perspective: int, turn_number: int) -> None: ...

    def drop_game(self, game_id: int) -> None: ...


class TurnSettingsReader(Protocol):
    """The settings of one stored turn; a turn that is not stored raises ``NotFoundError``.

    Settings stay readable at a superseded pre-host turn N, which turn-content reads
    hide, so a stored row at a turn always has readable settings there.
    Production passes :meth:`StoredTurnInfoReader.settings`.
    """

    def __call__(self, game_id: int, perspective: int, turn_number: int, /) -> GameSettings: ...


class StoredTurnFacts(Protocol):
    """What turn-write invalidation reads about stored turns.

    Production passes the stack's ``StoredTurnInfoReader``.
    """

    def settings(self, game_id: int, perspective: int, turn_number: int) -> GameSettings:
        """The stored turn's settings; a turn that is not stored raises ``NotFoundError``."""
        ...

    def board_depends_on_prior(self, game_id: int, perspective: int, turn_number: int) -> bool:
        """True when the stored turn's board is normalized against its prior turn."""
        ...

    def board_owner_ids(self, game_id: int, perspective: int, turn_number: int) -> frozenset[int]:
        """Owners of the stored turn's scoreboard rows; empty when it is not stored."""
        ...

    def roster_player_ids(self, game_id: int, perspective: int, turn_number: int) -> frozenset[int]:
        """Ids of the stored turn's players, its own player included; empty when not stored."""
        ...


@dataclass(frozen=True)
class AcceleratedStartFacts:
    """What one game's stored info says about its accelerated start.

    ``superseded_turn`` is N when the game is accelerated (N >= 2) and closed, else None.
    """

    superseded_turn: int | None


def turn_store_key(game_id: int, perspective: int, turn_number: int) -> str:
    """Storage key of one stored turn document."""
    return f"{perspective_turns_prefix(game_id, perspective)}/{turn_number}"


def _is_missing_settings_field(err: DaciteError) -> bool:
    if not isinstance(err, MissingValueError):
        return False
    path = err.field_path or ""
    return path == "settings" or path.startswith("settings.")


class StoredTurnInfoReader:
    """Decode stored turns, through the process ``TurnInfo`` cache, and cache their headers."""

    def __init__(
        self,
        storage: StorageBackend,
        turn_info_cache: TurnInfoReadThroughCache | None = None,
    ) -> None:
        self._storage = storage
        self._turn_info_cache = turn_info_cache
        self._settings_defaults_by_game: ReadThroughLruCache[int, dict] = ReadThroughLruCache(
            _GAME_CACHE_MAXSIZE
        )
        self._accelerated_start_facts_by_game: ReadThroughLruCache[int, AcceleratedStartFacts] = (
            ReadThroughLruCache(_GAME_CACHE_MAXSIZE)
        )
        self._header_by_turn: ReadThroughLruCache[StoredTurnKey, StoredTurnHeader] = (
            ReadThroughLruCache(_HEADER_CACHE_MAXSIZE)
        )
        self._census_by_turn: ReadThroughLruCache[StoredTurnKey, ShipIdCensus] = (
            ReadThroughLruCache(_CENSUS_CACHE_MAXSIZE)
        )
        self._opening_evidence_by_shell: ReadThroughLruCache[ShellKey, OpeningStarterEvidence] = (
            ReadThroughLruCache(_SHELL_CACHE_MAXSIZE)
        )
        self._opening_turn_attempts = OpeningTurnAttempts()

    @property
    def opening_turn_attempts(self) -> OpeningTurnAttempts:
        """This process's record of best-effort opening-turn fetches."""
        return self._opening_turn_attempts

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

    def _supersedable_turn(self, game_id: int) -> int | None:
        """Turn N from the game's raw stored settings, or None when it has no pre-host turn N.

        Read without decoding the game info, so a stored info that does not decode
        still answers for every game and turn.
        """
        defaults = self._game_settings_defaults(game_id)
        accelerated_turns = None if defaults is None else defaults.get("acceleratedturns")
        if not isinstance(accelerated_turns, int):
            return None
        return supersedable_pre_host_turn(accelerated_turns)

    def _superseded_turn(self, game_id: int) -> int | None:
        """The game's superseded pre-host turn N, or None.

        A game with no stored info has not closed accelerated start as far as storage
        knows; that answer is not cached, so the game's first stored info is read.
        """
        facts = self._accelerated_start_facts_by_game.get_or_load(
            game_id, lambda: self._load_accelerated_start_facts(game_id)
        )
        return None if facts is None else facts.superseded_turn

    def _load_accelerated_start_facts(self, game_id: int) -> AcceleratedStartFacts | None:
        try:
            info = read_stored_game_info(self._storage, game_id)
        except NotFoundError:
            return None
        return AcceleratedStartFacts(superseded_turn=superseded_pre_host_turn(info))

    def _is_superseded(self, game_id: int, turn_number: int, header: StoredTurnHeader) -> bool:
        """True when ``header`` is a pre-host turn N of a game whose accelerated start closed.

        The game's facts are read only for a pre-host document at its own turn N.
        """
        return (
            header.is_pre_host
            and is_first_reliable_scoreboard_turn(turn_number, header.settings)
            and self._superseded_turn(game_id) == turn_number
        )

    def is_superseded_document(self, game_id: int, turn_number: int, turn: TurnInfo) -> bool:
        """True when ``turn``, as turn ``turn_number`` of the game, would be hidden on read.

        Checked against the game's current stored info.
        """
        return self._is_superseded(game_id, turn_number, StoredTurnHeader.of(turn))

    def _is_hidden_stored_turn(
        self, game_id: int, perspective: int, turn_number: int, *, supersedable_turn: int | None
    ) -> bool:
        """True when the stored turn is the game's ``supersedable_turn`` N and is superseded.

        Only turn N decodes the stored document, and only a pre-host one there reads
        the game's accelerated-start facts.
        """
        return turn_number == supersedable_turn and self._is_superseded(
            game_id, turn_number, self._header(game_id, perspective, turn_number)
        )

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
        try:
            data = self._storage.get(turn_store_key(game_id, perspective, turn_number))
        except NotFoundError as exc:
            raise NotFoundError(
                str(exc), client_detail=turn_not_stored_client_detail(turn_number)
            ) from exc
        return self.deserialize_turn_json(
            game_id,
            require_dict(data, f"turn {turn_number} of game {game_id}"),
            error_prefix="Stored turn payload did not match the expected shape",
        )

    def _decode_stored_turn(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        """The stored document, hidden or not: a cached ``TurnInfo`` or a decode never cached."""
        cache = self._turn_info_cache
        if cache is not None:
            cached = cache.peek(game_id, perspective, turn_number)
            if cached is not None:
                return cached
        return self._load_turn_info_from_storage(game_id, perspective, turn_number)

    def _header(self, game_id: int, perspective: int, turn_number: int) -> StoredTurnHeader:
        def load() -> StoredTurnHeader:
            return StoredTurnHeader.of(self._decode_stored_turn(game_id, perspective, turn_number))

        return self._header_by_turn.get_or_load((game_id, perspective, turn_number), load)

    def _load_visible_turn(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        turn = self._load_turn_info_from_storage(game_id, perspective, turn_number)
        if self.is_superseded_document(game_id, turn_number, turn):
            raise NotFoundError(
                f"Turn {turn_number} of game {game_id} perspective {perspective} is a "
                "superseded pre-host turn.",
                client_detail=turn_not_stored_client_detail(turn_number),
            )
        return turn

    def _visible_turn_without_install(
        self, game_id: int, perspective: int, turn_number: int
    ) -> TurnInfo | None:
        """The visible stored turn's own totals and ships; None when not stored or hidden.

        A cached turn is reused (normalization never changes totals or ships); a miss
        decodes without normalizing and installs nothing. A stored turn that does not
        decode raises.
        """
        cache = self._turn_info_cache
        if cache is not None:
            cached = cache.peek(game_id, perspective, turn_number)
            if cached is not None:
                return cached
        try:
            return self._load_visible_turn(game_id, perspective, turn_number)
        except NotFoundError:
            return None

    def _load_raw_prior_turn(
        self, game_id: int, perspective: int, settings: GameSettings
    ) -> TurnInfo | None:
        """The stored prior chain turn of a normalizing board, read raw; None when not stored.

        Read without installing anything, so a run of omitting boards never recurses.
        """
        prior_turn_number = prior_chain_turn(settings, settings.turn)
        if prior_turn_number is None:
            raise CoreAPIError(
                f"Turn {settings.turn} of game {game_id} perspective {perspective} has no "
                "prior chain turn to normalize its scoreboard against.",
                client_detail=(
                    f"The scoreboard of turn {settings.turn} could not be worked out. "
                    "The server log has the details."
                ),
            )
        return self._visible_turn_without_install(game_id, perspective, prior_turn_number)

    def _load_normalized_turn(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        """The visible stored turn with its scoreboard normalized against the raw prior."""
        turn = self._load_visible_turn(game_id, perspective, turn_number)
        return normalize_scoreboard(
            turn, lambda: self._load_raw_prior_turn(game_id, perspective, turn.settings)
        )

    def get_turn_info(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        """One normalized stored turn; a turn not stored, or hidden, raises ``NotFoundError``."""
        cache = self._turn_info_cache
        if cache is None:
            return self._load_normalized_turn(game_id, perspective, turn_number)
        return cache.get_or_fill(
            game_id,
            perspective,
            turn_number,
            lambda: self._load_normalized_turn(game_id, perspective, turn_number),
        )

    def ship_id_census(
        self, game_id: int, perspective: int, turn_number: int
    ) -> ShipIdCensus | None:
        """The visible stored turn's ship id census; None when not stored or hidden.

        Cached until that turn or the game's info is written; a fill that overlaps
        such a write is returned but not cached, and a turn not visible is not cached.
        """
        census = ship_id_census_lookup(
            partial(self._visible_turn_without_install, game_id, perspective)
        )
        return self._census_by_turn.get_or_load(
            (game_id, perspective, turn_number), partial(census, turn_number)
        )

    def opening_starter_evidence(
        self, game_id: int, perspective: int
    ) -> OpeningStarterEvidence | None:
        """The shell's opening starter evidence from its stored turn 1; None when not stored.

        Cached until turn 1 or the game's info is written, with the same fill rules
        as :meth:`ship_id_census`, so a long chain decodes turn 1 once.
        """
        evidence = opening_starter_evidence_lookup(
            partial(self._visible_turn_without_install, game_id, perspective)
        )
        return self._opening_evidence_by_shell.get_or_load((game_id, perspective), evidence)

    def board_depends_on_prior(self, game_id: int, perspective: int, turn_number: int) -> bool:
        """True when the stored turn's raw board is normalized against its prior turn.

        Read on a raw decode, never the cache (which holds normalized boards), and
        not cached. A turn that is not stored answers False.
        """
        try:
            turn = self._load_turn_info_from_storage(game_id, perspective, turn_number)
        except NotFoundError:
            return False
        return board_depends_on_prior(turn)

    def board_owner_ids(self, game_id: int, perspective: int, turn_number: int) -> frozenset[int]:
        """Owners of the stored turn's scoreboard rows, hidden or not; empty when not stored.

        Normalization keeps every row's owner, so a cached turn answers as well as
        a raw decode.
        """
        try:
            turn = self._decode_stored_turn(game_id, perspective, turn_number)
        except NotFoundError:
            return frozenset()
        return frozenset(score.ownerid for score in turn.scores)

    def roster_player_ids(self, game_id: int, perspective: int, turn_number: int) -> frozenset[int]:
        """Ids of the stored turn's players, hidden or not; empty when not stored."""
        try:
            turn = self._decode_stored_turn(game_id, perspective, turn_number)
        except NotFoundError:
            return frozenset()
        return frozenset(player.id for player in iter_turn_players(turn))

    def settings(self, game_id: int, perspective: int, turn_number: int) -> GameSettings:
        """One stored turn's settings, hidden or not, cached until that turn is written again.

        A fill that overlaps any turn write is returned but not cached, so a
        decode of the replaced document never outlives the write's eviction.
        """
        return self._header(game_id, perspective, turn_number).settings

    def is_stored(self, game_id: int, perspective: int, turn_number: int) -> bool:
        """True when the turn is stored and not hidden."""
        try:
            self._storage.get(turn_store_key(game_id, perspective, turn_number))
        except NotFoundError:
            return False
        return not self._is_hidden_stored_turn(
            game_id, perspective, turn_number, supersedable_turn=self._supersedable_turn(game_id)
        )

    def list_stored_turn_numbers(self, game_id: int, perspective: int) -> list[int]:
        """Sorted turn numbers stored for a perspective, without a hidden turn."""
        supersedable_turn = self._supersedable_turn(game_id)
        return [
            turn_number
            for turn_number in list_int_segments(
                self._storage, perspective_turns_prefix(game_id, perspective)
            )
            if turn_number >= 1
            and not self._is_hidden_stored_turn(
                game_id, perspective, turn_number, supersedable_turn=supersedable_turn
            )
        ]

    def list_stored_turn_perspectives(self, game_id: int, turn_number: int) -> list[int]:
        """Sorted perspective slots (0 or 1-based) storing the turn, without a hidden turn."""
        turn_label = str(turn_number)
        supersedable_turn = self._supersedable_turn(game_id)
        return [
            perspective
            for perspective in list_int_segments(self._storage, game_storage_prefix(game_id))
            if turn_label
            in list_segments(self._storage, perspective_turns_prefix(game_id, perspective))
            and not self._is_hidden_stored_turn(
                game_id, perspective, turn_number, supersedable_turn=supersedable_turn
            )
        ]

    def record_turn_write(self, game_id: int, perspective: int, turn_number: int) -> None:
        """Bring the caches up to date with a turn document just written to storage.

        Drops the decoded turn and the decoded next turn, whose normalization may
        have read the replaced document, then the turn's census (which reads only
        its own document), the shell's opening evidence when the turn is turn 1, and
        the turn's header entry. Nothing is installed and nothing is decoded, so this
        cannot fail; the next read decodes afresh.
        """
        cache = self._turn_info_cache
        if cache is not None:
            cache.drop(game_id, perspective, turn_number)
            cache.drop(game_id, perspective, turn_number + 1)
        self._census_by_turn.drop((game_id, perspective, turn_number))
        if turn_number == OPENING_TURN:
            self._opening_evidence_by_shell.drop((game_id, perspective))
        self._header_by_turn.drop((game_id, perspective, turn_number))

    def record_game_info_write(self, game_id: int) -> None:
        """Bring the caches up to date with the game's stored info just written.

        Drops the game's settings defaults and accelerated-start facts first, then
        its decoded turns, then its censuses and opening evidence (whose visibility
        depends on the info), then its turn headers: a fill that starts after a drop
        reads through the caches already dropped, and a fill that overlaps a drop
        is not cached. The game's failed opening-turn fetches are forgotten last.
        """
        self._settings_defaults_by_game.drop(game_id)
        self._accelerated_start_facts_by_game.drop(game_id)
        cache = self._turn_info_cache
        if cache is not None:
            cache.drop_game(game_id)
        self._census_by_turn.drop_where(lambda key: key[0] == game_id)
        self._opening_evidence_by_shell.drop_where(lambda key: key[0] == game_id)
        self._header_by_turn.drop_where(lambda key: key[0] == game_id)
        self._opening_turn_attempts.drop_game(game_id)
