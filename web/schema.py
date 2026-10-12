"""Application/session and discovery contracts."""
from typing import Literal
from pydantic import Field, JsonValue, RootModel
from inventory.schema import WireModel


class LoginRequest(WireModel):
    password: str = ''


class SessionResult(WireModel):
    authenticated: bool
    no_auth: bool


class ModelInfo(WireModel):
    name: str
    errors: dict[str, JsonValue]


class MetaResult(WireModel):
    schema_version: int
    model: ModelInfo


class Category(WireModel):
    name: str
    children: list[str]


class CategoriesResult(RootModel[list[Category]]):
    pass


class OpenAPIInfo(WireModel):
    title: str
    version: str
    description: str


class OpenAPIResult(WireModel):
    openapi: Literal['3.1.0']
    info: OpenAPIInfo
    paths: dict[str, dict[str, JsonValue]]
    components: dict[str, JsonValue]


class ClientEvent(WireModel):
    time: str = ''
    kind: str
    recording_id: str = ''
    batch_id: str = ''
    message: str = ''
    name: str = ''
    status: str = ''
    pending: int | None = None


class ClientEventsRequest(WireModel):
    events: list[ClientEvent]


class ClientEventsResult(WireModel):
    accepted: int
    dropped: int


class QRResult(RootModel[str]):
    root: str = Field(json_schema_extra={'format': 'binary'})
