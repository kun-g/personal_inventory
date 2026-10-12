"""Item, attributes, book and consumable wire contracts (no runtime validation)."""
from typing import Literal

from pydantic import Field, JsonValue, RootModel
from inventory.schema import WireModel, ReasonRequest, VersionRequest
from inventory.jobs.schema import JobFailure


# Mirrored from service.USAGE_CODES; contract tests check all codes and labels.
UsageCode = Literal['often', 'sometimes', 'rare', 'unused']
UsageInput = Literal['often', 'sometimes', 'rare', 'unused', '常用', '偶尔', '很少', '没用过']

MASK_DESCRIPTION = ('For parameters marked mask, value and evidence show only the last four characters '
                    '(shorter strings are unchanged) by default. GET reveal=1 returns the original. '
                    'Writing back the unchanged masked value and evidence preserves the stored originals; '
                    'other values containing masking bullets are rejected.')


class ItemFields(WireModel):
    name: str = Field(default='', max_length=150, description='Trimmed; blank becomes 待识别物品.')
    location_id: str | int
    quantity: JsonValue = Field(default=None, description='When precision is unknown, any supplied JSON is ignored and quantity is stored/returned as null. Otherwise a finite non-negative number or numeric string up to 1e9 is required; booleans are rejected.')
    precision: Literal['exact', 'estimate', 'unknown'] = Field(default='unknown', description='unknown normalizes quantity to null, regardless of the supplied quantity.')
    unit: str = Field(default='件', max_length=20, description='Must remain nonempty after trimming.')
    category: str = Field(default='', max_length=80)
    model: str = Field(default='', max_length=150)
    condition: Literal['untested', 'usable', 'broken', 'disposed', 'incoming'] = 'untested'
    identity: Literal['pending', 'confirmed'] = 'pending'
    notes: str = Field(default='', max_length=5000)
    photos: list[str] = Field(default=[], max_length=8, description='Uploaded user photos only; creation needs at least one, editing may remove all.')


class CreateItem(ItemFields):
    id: str | int
    operation_id: str | int
    # Web creation ignores reason; actor=mcp requires it on the same endpoint.
    reason: JsonValue = None


class AgentCreateItem(CreateItem):
    reason: str


class UpdateItem(ItemFields, VersionRequest):
    id: str | int
    usage_frequency: UsageInput | None = Field(default_factory=lambda: None,
                                              description='Omitted: preserve the current frequency; null: clear it. Chinese labels normalize to the corresponding English code.')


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
    usage_frequency: UsageCode | None = None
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
    item_type: str = Field(default='', description='Exact item type stored on the attribute document, such as 鼠标.')


class AttributeQuery(WireModel):
    reveal: str = Field(default='', description=MASK_DESCRIPTION + ' Query values 1, true and yes reveal originals (case-insensitive, surrounding whitespace ignored); other values keep masking.')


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
    value: str = Field(description=MASK_DESCRIPTION)
    source: str
    confidence: str
    evidence: str = Field(default='', description=MASK_DESCRIPTION)


class AttributeDocument(WireModel):
    capabilities: list[AttributeFact] = []
    parameters: dict[str, AttributeFact] = {}
    item_type: str = Field(default='', description='Optional type within the category. Omitted on documents saved before types existed.')


class SetAttributes(VersionRequest):
    # normalize_document treats missing/null lists/maps as empty.
    document: dict[str, JsonValue]


class AttributeGap(WireModel):
    key: str
    label: str
    capture: str
    identity: bool
    mask: bool = Field(description=MASK_DESCRIPTION)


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
    mask: bool = Field(description=MASK_DESCRIPTION)
    choices: list[str] = []


class ItemTypeSchema(WireModel):
    inherit: bool = False
    custom: bool = False
    parameters: dict[str, ParameterSchema] = {}


class CategoryAttributeSchema(WireModel):
    capabilities: list[str]
    parameters: dict[str, ParameterSchema]
    extraction: str
    types: dict[str, ItemTypeSchema] = {}
    legacy_parameters: dict[str, ParameterSchema] = {}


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
    filter: Literal['attention', 'all', 'restock', 'expiry', 'moisture'] = 'attention'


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
