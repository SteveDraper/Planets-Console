"""Release asset download: the file is kept only when it is the published one."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from api.console_release import SemVer
from api.exceptions import GitHubDownloadCorruptError, UpstreamGitHubError
from api.github_releases import download_release_asset, release_asset_url

_CONTENT = b"installer content"
_URL = "https://github.com/SteveDraper/Planets-Console/releases/download/v0.1.12/app.dmg"
_CDN_URL = "https://release-assets.githubusercontent.com/app.dmg?signature=secret"


def _ignore_progress(_received_bytes: int) -> None:
    pass


def _download(
    destination: Path,
    *,
    size: int = len(_CONTENT),
    sha256: str = hashlib.sha256(_CONTENT).hexdigest(),
    on_progress: Callable[[int], None] = _ignore_progress,
) -> None:
    download_release_asset(_URL, destination, size=size, sha256=sha256, on_progress=on_progress)


def test_asset_address_is_built_from_the_version_and_name():
    assert release_asset_url(SemVer(0, 1, 12), "app.dmg") == _URL


def test_download_follows_githubs_redirect_and_reports_progress(github, tmp_path):
    def reply(request: httpx.Request) -> httpx.Response:
        if str(request.url) == _CDN_URL:
            return httpx.Response(200, content=iter([_CONTENT[:9], _CONTENT[9:]]))
        return httpx.Response(302, headers={"Location": _CDN_URL})

    requests = github(reply)
    progress: list[int] = []
    _download(tmp_path / "app.dmg", on_progress=progress.append)

    assert (tmp_path / "app.dmg").read_bytes() == _CONTENT
    assert progress == [9, len(_CONTENT)]
    assert [str(request.url) for request in requests] == [_URL, _CDN_URL]
    for request in requests:
        assert request.headers["User-Agent"] == "Planets-Console"
        assert set(request.extensions["timeout"].values()) == {30.0}


def test_download_stops_as_soon_as_it_passes_the_published_size(github, tmp_path):
    chunks_sent: list[bytes] = []

    def endless_body() -> Iterator[bytes]:
        while True:
            chunks_sent.append(_CONTENT)
            yield _CONTENT

    github(lambda _request: httpx.Response(200, content=endless_body()))
    with pytest.raises(GitHubDownloadCorruptError, match="larger"):
        _download(tmp_path / "app.dmg")
    assert len(chunks_sent) == 2
    assert (tmp_path / "app.dmg").stat().st_size <= len(_CONTENT)


@pytest.mark.parametrize(
    "expected",
    [
        {"size": len(_CONTENT) + 1},
        {"sha256": hashlib.sha256(b"another file").hexdigest()},
    ],
)
def test_a_short_or_altered_file_is_corrupt(github, tmp_path, expected):
    github(lambda _request: httpx.Response(200, content=_CONTENT))
    with pytest.raises(GitHubDownloadCorruptError):
        _download(tmp_path / "app.dmg", **expected)


def _dropped_body(request: httpx.Request) -> Iterator[bytes]:
    yield _CONTENT[:9]
    raise httpx.ReadError("connection reset", request=request)


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (lambda _request: httpx.Response(404), "HTTP 404"),
        (lambda request: httpx.Response(200, content=_dropped_body(request)), "ReadError"),
        (
            lambda request: httpx.Response(302, headers={"Location": str(request.url)}),
            "TooManyRedirects",
        ),
    ],
)
def test_a_failed_request_is_an_upstream_error_but_not_a_corrupt_file(
    github, tmp_path, reply, message
):
    github(reply)
    with pytest.raises(UpstreamGitHubError, match=message) as raised:
        _download(tmp_path / "app.dmg")
    assert not isinstance(raised.value, GitHubDownloadCorruptError)


def test_a_file_that_cannot_be_written_is_not_a_download_failure(github, tmp_path):
    github(lambda _request: httpx.Response(200, content=_CONTENT))
    with pytest.raises(FileNotFoundError):
        _download(tmp_path / "missing" / "app.dmg")


def test_an_exception_from_the_progress_callback_stops_the_download(github, tmp_path):
    chunks_sent: list[bytes] = []

    def body() -> Iterator[bytes]:
        for chunk in (_CONTENT[:9], _CONTENT[9:]):
            chunks_sent.append(chunk)
            yield chunk

    class Stopped(Exception):
        pass

    def stop(_received_bytes: int) -> None:
        raise Stopped

    github(lambda _request: httpx.Response(200, content=body()))
    with pytest.raises(Stopped):
        _download(tmp_path / "app.dmg", on_progress=stop)
    assert chunks_sent == [_CONTENT[:9]]
