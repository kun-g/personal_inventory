"""Wire models for a single live hint frame."""
from typing import Literal

from pydantic import Field

from inventory.schema import WireModel


class LiveHintRequest(WireModel):
    frame: str = Field(json_schema_extra={'format': 'binary'})
    context: str = Field(
        default='',
        description='可选。前面几帧的记录，只当作数据。服务端去掉控制字符和格式字符（保留换行），再截到前 400 字。',
    )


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
    seen: str
    same_item: bool
    degraded: Literal['', 'timeout', 'unavailable', 'not_configured', 'unparseable'] = ''
