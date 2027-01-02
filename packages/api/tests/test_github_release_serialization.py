"""GitHub release JSON to ``GitHubRelease``: fields kept and shapes refused."""

from datetime import UTC, datetime

import pytest
from api.exceptions import UpstreamGitHubError
from api.models.github_release import GitHubRelease, GitHubReleaseAsset
from api.serialization.github_release import github_release_from_json

_PAYLOAD = {
    "tag_name": "v0.1.12",
    "published_at": "2026-12-30T00:40:23Z",
    "assets": [{"name": "installer.dmg", "size": 80370018}],
}


def test_release_keeps_its_fields_and_ignores_others():
    payload = {**_PAYLOAD, "html_url": "https://example.com/elsewhere", "draft": False}
    assert github_release_from_json(payload) == GitHubRelease(
        tag_name="v0.1.12",
        published_at=datetime(2026, 12, 30, 0, 40, 23, tzinfo=UTC),
        assets=[GitHubReleaseAsset(name="installer.dmg", size=80370018)],
    )


def test_an_asset_keeps_its_digest():
    asset = {**_PAYLOAD["assets"][0], "digest": "sha256:0a"}
    release = github_release_from_json({**_PAYLOAD, "assets": [asset]})
    assert release.assets == [
        GitHubReleaseAsset(name="installer.dmg", size=80370018, digest="sha256:0a")
    ]


@pytest.mark.parametrize(
    "payload",
    [
        [],
        "tag_name",
        None,
        {},
        {**_PAYLOAD, "tag_name": 12},
        {**_PAYLOAD, "published_at": None},
        {**_PAYLOAD, "published_at": "yesterday"},
        {**_PAYLOAD, "published_at": "2026-12-30T00:40:23"},
        {**_PAYLOAD, "assets": None},
        {**_PAYLOAD, "assets": ["installer.dmg"]},
        {**_PAYLOAD, "assets": [{"name": "installer.dmg"}]},
        {**_PAYLOAD, "assets": [{"name": "installer.dmg", "size": "80370018"}]},
    ],
)
def test_other_shapes_are_refused(payload):
    with pytest.raises(UpstreamGitHubError, match="unexpected shape"):
        github_release_from_json(payload)
