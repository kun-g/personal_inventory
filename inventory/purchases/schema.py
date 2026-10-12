"""Purchase link wire contracts. Domain commands still validate amounts and actions."""
from typing import Literal

from pydantic import JsonValue

from inventory.schema import VersionRequest, WireModel


class RecordPurchase(VersionRequest):
    id: str | None = None
    changes: dict[str, JsonValue]


class UpdatePurchase(VersionRequest):
    changes: dict[str, JsonValue]


class RevertPurchase(VersionRequest):
    history_id: int


class DecideLink(VersionRequest):
    line_id: str
    action: Literal['confirm', 'reject', 'correct', 'unlink']
    evidence: str | list[JsonValue] | None = None
    replacement_line_id: str | None = None
    source: Literal['manual', 'match'] | None = None


class PurchaseView(WireModel):
    item_id: str
    item_version: int
    quantity: JsonValue = None
    location_id: str
    condition: str
    records: list[JsonValue]
    links: list[JsonValue]
    suggestions: list[JsonValue]
    excluded: list[JsonValue]
    history: list[JsonValue]
    split_origin: JsonValue | None = None


class LinePurchases(WireModel):
    line_id: str
    active: bool
    source_note: str | None = None
    platform: str | None = None
    order_number: str | None = None
    items: list[JsonValue]
