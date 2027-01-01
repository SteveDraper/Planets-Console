"""Codec from GitHub's release JSON."""

from datetime import datetime

import dacite
from dacite.exceptions import DaciteError

from api.exceptions import UpstreamGitHubError
from api.models.github_release import GitHubRelease
from api.serialization.codecs import dataclass_deserialization_detail

_UNEXPECTED_SHAPE = "GitHub returned a release in an unexpected shape"


def _timestamp_from_json(value: object) -> datetime:
    """Parse an ISO 8601 time that states its UTC offset."""
    if isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            if timestamp.tzinfo is not None:
                return timestamp
    raise UpstreamGitHubError(f"{_UNEXPECTED_SHAPE} (a time is not ISO 8601 with a UTC offset).")


_RELEASE_DACITE_CONFIG = dacite.Config(type_hooks={datetime: _timestamp_from_json})


def github_release_from_json(payload: object) -> GitHubRelease:
    """Deserialize a release; raises ``UpstreamGitHubError`` on any other shape."""
    if not isinstance(payload, dict):
        raise UpstreamGitHubError(f"{_UNEXPECTED_SHAPE} (not a JSON object).")
    try:
        return dacite.from_dict(GitHubRelease, payload, config=_RELEASE_DACITE_CONFIG)
    except DaciteError as exc:
        raise UpstreamGitHubError(dataclass_deserialization_detail(_UNEXPECTED_SHAPE, exc)) from exc
