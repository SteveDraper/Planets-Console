"""SPA console update route: compare the installed app with the latest release."""

from typing import Annotated

from fastapi import APIRouter, Depends

from bff.core_client import CoreClient, get_core_client
from bff.transport.console_update_responses import (
    ConsoleUpdateCheckResponse,
    console_update_check_response,
)

router = APIRouter()

CoreClientDep = Annotated[CoreClient, Depends(get_core_client)]


@router.get("/check", response_model=ConsoleUpdateCheckResponse)
def check_for_console_update(core: CoreClientDep) -> ConsoleUpdateCheckResponse:
    """Ask GitHub for the latest release. 404 when this is not an installed app."""
    return console_update_check_response(core.check_for_console_update())
