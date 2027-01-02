"""Refuses requests that a page other than the console's own could have sent."""

import re

from fastapi import Request

from bff.errors import BFFForbiddenError

_LOOPBACK_HOST_HEADER = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(:\d+)?")


def require_same_origin(request: Request) -> None:
    """Dependency: ``Host`` must be a loopback name, and ``Origin`` must be that same address.

    CORS does not stop another site from sending a form POST, only from reading the answer.
    The ``Host`` test stops a site whose own name resolves to this computer.
    """
    host = request.headers.get("host", "")
    is_loopback = _LOOPBACK_HOST_HEADER.fullmatch(host) is not None
    if not is_loopback or request.headers.get("origin") != f"http://{host}":
        raise BFFForbiddenError("This request did not come from the console's own page.")
