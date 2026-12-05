"""The stored ``GameInfo`` of one game, decoded."""

from dacite.exceptions import DaciteError

from api.errors import ValidationError
from api.models.game import GameInfo
from api.serialization.codecs import dataclass_deserialization_detail
from api.serialization.game import game_info_from_json
from api.services.storage_json import require_dict
from api.storage.base import StorageBackend


def read_stored_game_info(storage: StorageBackend, game_id: int) -> GameInfo:
    """The game's stored info; a game with none raises ``NotFoundError``.

    A stored document that does not decode raises ``ValidationError``.
    """
    data = storage.get(f"games/{game_id}/info")
    try:
        return game_info_from_json(require_dict(data, f"game info {game_id}"))
    except DaciteError as err:
        raise ValidationError(
            dataclass_deserialization_detail(
                "Stored game info did not match the expected shape", err
            )
        ) from err
