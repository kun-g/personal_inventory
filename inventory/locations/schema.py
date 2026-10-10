"""Existing location request, projection and history shapes."""
from pydantic import Field, JsonValue, RootModel, StrictInt
from inventory.schema import WireModel, ReasonRequest


class CreateLocation(WireModel):
    id: str | int
    name: str
    code: str
    # Creation uses `parent_id or None`, unlike location edits.
    parent_id: JsonValue = None
    operation_id: str | None = None
    reason: JsonValue = None


class RenameLocation(WireModel):
    name: str
    operation_id: str | None = None


class LocationVersionRequest(ReasonRequest):
    version: StrictInt = Field(ge=1, description='Positive JSON integer token; booleans, strings and floating-point tokens such as 1.0 are rejected by the server. JSON Schema treats 1.0 as an integer and cannot enforce this lexical distinction; clients must send 1, not 1.0.')


class RevertLocation(LocationVersionRequest):
    history_id: int


class UpdateLocation(LocationVersionRequest):
    # Factories keep these optional without advertising a wire default that a
    # generated client might send and accidentally change untouched fields.
    name: str = Field(default_factory=str, description='Omitted: preserve the current name.')
    code: str = Field(default_factory=str, description='Omitted: preserve the current short code.')
    parent_id: str | int | None = Field(default_factory=lambda: None,
                                      description='Omitted: preserve the parent; null: move to the top level.')


class ArchiveLocation(LocationVersionRequest):
    archived: bool


class Location(WireModel):
    id: str
    code: str
    name: str
    parent_id: str | None
    created_at: str
    version: int
    archived: int
    is_system: int
    system_type: str | None


class CountedLocation(Location):
    count: int


class LocationsResult(RootModel[list[CountedLocation]]):
    pass


class LocationChanged(Location):
    history_id: int


class LocationDeleted(WireModel):
    id: str
    deleted: bool
    version: int
    history_id: int


class LocationHistoryEntry(WireModel):
    id: int
    location_id: str
    kind: str
    before_json: str | None
    after_json: str | None
    version: int
    reason: str
    created_at: str
    actor: str
    operation_id: str | None


class LocationHistory(RootModel[list[LocationHistoryEntry]]):
    pass
