"""Collection, review, feedback and atomic candidate merge contracts."""
from typing import Literal

from pydantic import Field, JsonValue, RootModel
from inventory.schema import WireModel, VersionRequest, OperationRequest
from inventory.jobs.schema import JobFailure, JobReference
from inventory.items.schema import ItemFields, Item, AttributeDocument


class CollectBatch(WireModel):
    id: str
    photos: list[str]
    location_id: str
    source_item_id: str | None = None
    note: str = ''
    photo_notes: dict[str, str] = {}
    operation_id: str | None = None
    reason: JsonValue = None


class AgentCollectBatch(CollectBatch):
    operation_id: str
    reason: str


class CandidateInput(ItemFields):
    id: str
    # Only literal true selects a row; other JSON is accepted as unselected.
    selected: JsonValue = False


class SaveDraft(WireModel):
    version: int | float | bool
    # Saved candidates are copied from storage without inspecting their fields.
    candidates: list[CandidateInput | dict[str, JsonValue]]
    operation_id: str | None = None


class CommitBatch(SaveDraft):
    operation_id: str
    separate_candidate_ids: list[str] = []


class CommitCandidates(VersionRequest):
    candidate_ids: list[str]
    changes: dict[str, dict[str, JsonValue]] = {}
    separate_candidate_ids: list[str] = []


class GiveFeedback(OperationRequest):
    version: int | float | bool
    candidate_ids: list[str]
    opinion: str


class RegroupCandidates(OperationRequest):
    version: int
    action: Literal['merge', 'split']
    candidate_ids: list[str]


class DismissLinked(OperationRequest):
    version: int
    candidate_id: str | None = None
    # Ignored when candidate_id is supplied.
    item_id: JsonValue = None
    photos: JsonValue = None


class MergeCandidate(VersionRequest):
    candidate_id: str
    item_id: str
    item_version: int
    attribute_version: int
    quantity_mode: Literal['same_item', 'add_stock']
    photos: list[str]
    choices: dict[str, str] = {}


class PhotoAssessment(WireModel):
    photo_id: str
    angles: list[str]
    issues: list[str]
    showcase_ok: bool


class Candidate(WireModel):
    id: str
    name: str
    location_id: str
    quantity: float | str | None = Field(description='Read projection preserves legacy quantities, including stored text, just like Item; writes validate quantities separately.')
    precision: str
    unit: str
    category: str
    model: str
    condition: str
    identity: str
    notes: str
    photos: list[str]
    selected: bool
    saved: bool
    feedback_history: list[dict[str, JsonValue]] = []
    quantity_locked: bool = False
    quantity_evidence: list[str] = []
    source_candidate_ids: list[str] = []
    photo_assessments: list[PhotoAssessment] = []
    attributes: AttributeDocument | None = None
    merged_into: str | None = None
    merge_id: str | None = None


class Feedback(JobFailure):
    id: str
    candidate_ids: list[str]
    opinion: str
    status: str
    result: list[dict[str, JsonValue]] | None
    created_at: str
    job: JobReference


class LinkedItem(WireModel):
    id: str
    name: str


class DismissedLink(WireModel):
    photo_id: str
    item_id: str


class Batch(JobFailure):
    id: str
    photos: list[str]
    location_id: str
    status: str
    progress: int
    candidates: list[Candidate]
    version: int
    created_at: str
    updated_at: str
    source_item_id: str | None
    attempts: int
    retry_at: float | None
    note: str
    photo_notes: dict[str, str]
    dismissed_links: list[DismissedLink]
    existing_links: dict[str, list[LinkedItem]]
    feedback: list[Feedback]
    job: JobReference | None = None


class BatchesResult(RootModel[list[Batch]]):
    pass


class DuplicateQuery(WireModel):
    item_id: str | None = None


class DuplicateMatch(WireModel):
    item_id: str
    name: str
    model: str
    location_id: str
    score: float
    same_identity: bool
    reasons: list[str]
    suggested_action: str
    signals: dict[str, float]


class MergeConflict(WireModel):
    field: str
    existing: str
    candidate: str


class MergePlan(WireModel):
    item: Item
    attribute_version: int
    conflicts: list[MergeConflict]
    comparison: DuplicateMatch
    warnings: list[str]
    suggested_action: str
    attribute_notice: str
    photos: list[str]
    candidate_quantity: dict[str, JsonValue]
    candidate_location_id: str
    attributes: AttributeDocument
    candidate_attributes: AttributeDocument


class DuplicateMatches(WireModel):
    batch_id: str
    candidate_id: str
    version: int
    matches: list[DuplicateMatch]


class DuplicateMergePlan(WireModel):
    batch_id: str
    candidate_id: str
    version: int
    merge_plan: MergePlan


class DuplicatesResult(RootModel[DuplicateMatches | DuplicateMergePlan]):
    pass


class CandidateMerged(WireModel):
    item: Item
    history_id: int
    attribute_history_id: int | None
    attribute_version: int
    merge_id: str
    batch_id: str
    candidate_id: str
    version: int


class CandidateMergeRecord(WireModel):
    id: str
    batch_id: str
    candidate_id: str
    item_id: str
    history_id: int
    attribute_history_id: int | None
    undo_attribute_history_id: int | None
    item_version: int
    attribute_version: int
    reverted: int
    created_at: str
    version: int


class CandidateMergeReverted(WireModel):
    item: Item
    merge_id: str
    batch_id: str
    candidate_id: str
    version: int
    reverted: bool
