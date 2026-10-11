"""Wire models for a single live hint frame."""
from typing import Literal

from pydantic import Field

from inventory.schema import WireModel


class LiveHintRequest(WireModel):
    frame: str = Field(json_schema_extra={'format': 'binary'})


class LiveMatch(WireModel):
    id: str
    name: str
    location: str
    thumbnail: str | None = None


class LiveHint(WireModel):
    name: str
    model_visible: bool
    missing_evidence: str
    action: str
    possible_matches: list[LiveMatch]
    capture_suggested: bool
    degraded: Literal['', 'timeout', 'unavailable', 'not_configured', 'unparseable'] = ''
