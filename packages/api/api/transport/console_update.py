"""HTTP body for starting a console update."""

from typing import Annotated

from pydantic import BaseModel, PlainValidator

from api.console_release import SemVer, parse_semver


def _parse_version(raw: object) -> SemVer:
    if not isinstance(raw, str):
        raise ValueError("version must be a string")
    return parse_semver(raw)


class StartConsoleUpdateBody(BaseModel):
    """The version to install, as the update check reported it."""

    version: Annotated[SemVer, PlainValidator(_parse_version, json_schema_input_type=str)]
