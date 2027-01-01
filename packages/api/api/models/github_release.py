"""A GitHub Release as GitHub publishes it. Field names match GitHub's."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class GitHubReleaseAsset:
    name: str
    size: int
    """Size in bytes."""


@dataclass(frozen=True)
class GitHubRelease:
    tag_name: str
    published_at: datetime
    assets: list[GitHubReleaseAsset]
