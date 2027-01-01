"""SPA console update routes: check for a newer release, and install it."""

from typing import Annotated

from api.transport.console_update import StartConsoleUpdateBody
from fastapi import APIRouter, Depends

from bff.core_client import CoreClient, get_core_client
from bff.same_origin import require_same_origin
from bff.transport.console_update_responses import (
    ConsoleUpdateCheckResponse,
    ConsoleUpdateStateResponse,
    console_update_check_response,
    console_update_state_response,
)

router = APIRouter()

CoreClientDep = Annotated[CoreClient, Depends(get_core_client)]
_SAME_ORIGIN = [Depends(require_same_origin)]


@router.get("/check", response_model=ConsoleUpdateCheckResponse)
def check_for_console_update(core: CoreClientDep) -> ConsoleUpdateCheckResponse:
    """Ask GitHub for the latest release. 404 when this is not an installed app."""
    return console_update_check_response(core.check_for_console_update())


@router.get("/state", response_model=ConsoleUpdateStateResponse)
def get_console_update_state(core: CoreClientDep) -> ConsoleUpdateStateResponse:
    """The state of this process's one update. Makes no request to GitHub."""
    return console_update_state_response(core.get_console_update_state())


@router.post("/start", response_model=ConsoleUpdateStateResponse, dependencies=_SAME_ORIGIN)
def start_console_update(
    body: StartConsoleUpdateBody, core: CoreClientDep
) -> ConsoleUpdateStateResponse:
    """Download and prepare a version, or join the update under way.

    409 when the last check did not offer that version.
    """
    return console_update_state_response(core.start_console_update(body))


@router.post("/cancel", response_model=ConsoleUpdateStateResponse, dependencies=_SAME_ORIGIN)
def cancel_console_update(core: CoreClientDep) -> ConsoleUpdateStateResponse:
    """Abandon a download or preparation."""
    return console_update_state_response(core.cancel_console_update())


@router.post("/dismiss", response_model=ConsoleUpdateStateResponse, dependencies=_SAME_ORIGIN)
def dismiss_console_update_failure(core: CoreClientDep) -> ConsoleUpdateStateResponse:
    """Clear a failure, so that an update can be started again."""
    return console_update_state_response(core.dismiss_console_update_failure())


@router.post("/restart", response_model=ConsoleUpdateStateResponse, dependencies=_SAME_ORIGIN)
def restart_into_console_update(core: CoreClientDep) -> ConsoleUpdateStateResponse:
    """Restart into the prepared version."""
    return console_update_state_response(core.restart_into_console_update())
