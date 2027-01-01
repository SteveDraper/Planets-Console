"""GitHub replaced at httpx's transport, so the code under test runs its real client."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

GitHubReply = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def github(monkeypatch) -> Callable[[GitHubReply], list[httpx.Request]]:
    """Answer every httpx request with ``reply``; returns the list of requests made."""

    def answer_with(reply: GitHubReply) -> list[httpx.Request]:
        requests: list[httpx.Request] = []

        def handle_request(_transport, request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return reply(request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_request)
        return requests

    return answer_with
