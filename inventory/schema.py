"""Shared wire models. These describe HTTP; they do not replace domain validation.

Unknown fields remain accepted unless a domain request forbids them (audits),
as do historical receipt extensions. Deliberately
unconstrained JSON fields are called out where the existing service ignores or
preserves them. Do not use model_dump() to rewrite a command or receipt.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue, RootModel


class WireModel(BaseModel):
    model_config = ConfigDict(extra='allow')


class EmptyRequest(WireModel):
    """No query parameters are read; unknown parameters are ignored."""


class IgnoredBody(RootModel[JsonValue]):
    """No body is required or inspected; any supplied JSON value is ignored."""


class OperationRequest(WireModel):
    operation_id: str | int


class ReasonRequest(OperationRequest):
    reason: str


class VersionRequest(ReasonRequest):
    # Existing non-strict version comparisons also accept 1.0 and true for 1.
    version: int | float | bool


class RevertRequest(VersionRequest):
    history_id: int


class OkResult(WireModel):
    ok: bool


class ErrorEnvelope(WireModel):
    """details may also be repeated at the top level for legacy clients."""
    error: str
    code: str
    retry: Literal['never', 'refresh', 'wait', 'same']
    details: dict[str, JsonValue]


class HistoryEntry(WireModel):
    id: int
    item_id: str
    before_json: str | None
    after_json: str | None
    reason: str
    created_at: str
    actor: str
    operation_id: str | None


class HistoryResult(RootModel[list[HistoryEntry]]):
    pass


class OperationReceipt(WireModel):
    kind: str
    # Receipts preserve the original result, including pre-contract snapshots.
    result: dict[str, JsonValue]
