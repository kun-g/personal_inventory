"""Item, attributes, book and consumable wire contracts (no runtime validation)."""
from typing import Literal

from pydantic import Field, JsonValue, RootModel
from inventory.schema import WireModel, ReasonRequest, VersionRequest
from inventory.jobs.schema import JobFailure


class ItemFields(WireModel):
    name: str = ''
    location_id: str | int
    quantity: JsonValue = Field(default=None, description='Numeric strings accepted; ignored when precision is unknown.')
    precision: Literal['exact', 'estimate', 'unknown'] = 'unknown'
    unit: str = '件'
    category: str = ''
    model: str = ''
    condition: Literal['untested', 'usable', 'broken', 'disposed', 'incoming'] = 'untested'
    identity: Literal['pending', 'confirmed'] = 'pending'
    notes: str = ''
    photos: list[str] = []


class CreateItem(ItemFields):
    id: str | int
    operation_id: str | int
    # Web creation ignores reason; the dedicated agent request requires it.
    reason: JsonValue = None


class AgentCreateItem(CreateItem):
    reason: str


class UpdateItem(ItemFields, VersionRequest):
    id: str | int
    usage_frequency: str | None = None


class Item(WireModel):
    id: str
    name: str
    location_id: str
    quantity: float | str | None = Field(description='Read projection preserves legacy SQLite values, including malformed text; writes validate quantities separately.')
    precision: str
    unit: str
    category: str
    model: str
    condition: str
    identity: str
    notes: str
    photos: list[str]
    usage_frequency: str | None = None
    source: str | None
    created_at: str
    updated_at: str
    version: int


class ItemsResult(RootModel[list[Item]]):
    pass


class ItemQuery(WireModel):
    capability: str = ''
    parameter: str = ''
    value: str = ''
    category: str = ''


class AttributeQuery(WireModel):
    reveal: str = ''


class AttributeSearchQuery(ItemQuery, AttributeQuery):
    pass


class MoveStock(VersionRequest):
    quantity: float | str
    location_id: str | int
    target_item_id: str | int | None = None


class StockMoved(WireModel):
    source: Item
    target: Item


class AttributeFact(WireModel):
    value: str
    source: str
    confidence: str
    evidence: str = ''


class AttributeDocument(WireModel):
    capabilities: list[AttributeFact] = []
    parameters: dict[str, AttributeFact] = {}


class SetAttributes(VersionRequest):
    # normalize_document treats missing/null lists/maps as empty.
    document: dict[str, JsonValue]


class AttributeGap(WireModel):
    key: str
    label: str
    capture: str
    identity: bool
    mask: bool


class AttributeGaps(WireModel):
    has_schema: bool
    missing: list[AttributeGap]
    optional_missing: list[AttributeGap]
    unknown_keys: list[str]
    unknown_capabilities: list[str]


class AttributeResult(AttributeGaps):
    item_id: str
    name: str
    model: str
    category: str
    location_id: str
    condition: str
    identity: str
    version: int
    document: AttributeDocument


class AttributeHistoryEntry(WireModel):
    id: int
    reason: str
    created_at: str
    before: AttributeDocument | None
    after: AttributeDocument | None


class AttributeView(AttributeResult):
    history: list[AttributeHistoryEntry]


class AttributesChanged(AttributeResult):
    history_id: int


class AttributesReverted(AttributesChanged):
    reverted_history_id: int


class AttributeMatch(AttributeGaps):
    id: str
    name: str
    model: str
    category: str
    location_id: str
    condition: str
    identity: str
    document: AttributeDocument


class AttributeMatches(WireModel):
    matches: list[AttributeMatch]


class ParameterSchema(WireModel):
    label: str
    required: bool
    capture: str
    identity: bool
    mask: bool


class CategoryAttributeSchema(WireModel):
    capabilities: list[str]
    parameters: dict[str, ParameterSchema]
    extraction: str


class AttributeSchemas(WireModel):
    confidence_by_source: dict[str, list[str]]
    schemas: dict[str, CategoryAttributeSchema]


class BookLookup(WireModel):
    isbn: str


class BookAttempt(JobFailure):
    provider: str
    status: str
    message: str


class BookCandidate(WireModel):
    provider: str
    source_url: str
    cover_url: str
    document: AttributeDocument
    warnings: list[str]
    conflicts: list[str]


class BookLookupResult(WireModel):
    id: str
    item_id: str
    isbn: str
    item_version: int
    attribute_version: int
    created_at: str
    status: str
    candidates: list[BookCandidate]
    attempts: list[BookAttempt]
    message: str | None = None
    current_parameters: dict[str, AttributeFact]


class ApplyBookCandidate(ReasonRequest):
    lookup_id: str | int
    candidate_index: int
    fields: list[str]
    overwrite_fields: list[str] = []


class ConsumableQuery(WireModel):
    days: str = '30'
    filter: str = 'attention'


class ConsumableAction(VersionRequest):
    action: Literal['record_remaining', 'restock', 'replace_desiccant']
    # replace_desiccant does not inspect these fields.
    quantity: JsonValue = None
    precision: JsonValue = None
    unit: JsonValue = None


class ConsumableActionResult(AttributesChanged):
    consumable_action: str


class RestockThreshold(WireModel):
    raw: str
    operator: str
    quantity: float
    unit: str


class Consumable(WireModel):
    id: str
    name: str
    category: str
    location_id: str
    location: str
    version: int
    threshold: RestockThreshold | None
    expires_on: str | None
    damp_sensitive: bool
    quantity: float | None
    precision: str
    unit: str
    desiccant_replaced_on: str | None
    observed_quantity: float | None
    observed_precision: str
    observed_on: str | None
    projected: bool
    status: list[str]
    needs: list[str]
    reason: str
    attention: bool
    consumption_rate: float | None
    rate_source: str
    rate_sample_days: int
    remaining_days: int | None
    runs_out_on: str | None
    days_left: int | None
    remind_on: str | None
    buffer_days: int
    expiry_basis: str | None
    desiccant_due: bool
    desiccant_due_on: str | None
    damp_hint: str


class ConsumablesResult(WireModel):
    generated_at: str
    horizon_days: int
    items: list[Consumable]
    summary: dict[str, int]


class CompletionSuggestion(WireModel):
    id: str
    kind: str
    title: str
    tip: str
    source: str
    target: dict[str, str]


class CompletionEvaluation(JobFailure):
    status: str
    photos_assessed: bool


class CompletionResult(WireModel):
    item_id: str
    suggestions: list[CompletionSuggestion]
    evaluation: CompletionEvaluation
