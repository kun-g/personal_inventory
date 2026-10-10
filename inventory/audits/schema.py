"""Location inspection plans, findings, decisions and receipts."""
from typing import Literal

from pydantic import ConfigDict, Field, JsonValue
from inventory.schema import WireModel, ReasonRequest
from inventory.items.schema import UsageCode, UsageInput


AuditResult = Literal['present', 'missing']
IdleActionCode = Literal['keep', 'give', 'sell', 'discard']


class AuditRequest(ReasonRequest):
    model_config = ConfigDict(extra='forbid')
    reason: str = Field(max_length=250)


class AuditLine(WireModel):
    model_config = ConfigDict(extra='forbid')
    item_id: str | int
    result: AuditResult
    note: str = Field(default='', max_length=500)
    usage: UsageInput | None = Field(default=None, description='Omitted or null: preserve the current frequency. Chinese labels normalize to English codes.')


class AuditExtra(WireModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(default='', max_length=150)
    note: str = Field(default='', max_length=500)
    photos: list[str] = []
    observation_id: JsonValue = None


class RecordLocationAudit(AuditRequest):
    lines: list[AuditLine]
    extras: list[AuditExtra] = []


class PlaceFoundItem(AuditRequest):
    location_id: str | int


class DecideIdleCandidate(AuditRequest):
    item_id: str | int
    location_id: str | int
    action: IdleActionCode


class AuditWarning(WireModel):
    code: str
    message: str


class IdleAction(WireModel):
    action: IdleActionCode
    label: str


class IdleCandidate(WireModel):
    item_id: str
    name: str
    usage: Literal['rare', 'unused']
    usage_label: str
    held_days: int
    created_at: str
    actions: list[IdleAction]


class AuditBrief(WireModel):
    id: str
    status: str
    reason: str
    interval_days: int
    completed_at: str
    reverted_at: str | None
    next_due_at: str
    counts: dict[str, int]


class MissingFinding(WireModel):
    id: int
    kind: str
    item_id: str
    name: str
    note: str
    audit_id: str
    opened_at: str
    age_days: int
    needs_confirmation: bool
    confirmation_hint: str | None
    current_location_id: str | None
    still_here: bool
    condition: str | None


class LocatedFinding(MissingFinding):
    location_id: str
    location_name: str | None
    path: list[str]
    current_location_name: str | None


class PendingFinding(WireModel):
    kind: str
    observation_id: str
    name: str
    note: str
    audit_id: str


class ExpectedItem(WireModel):
    item_id: str
    name: str
    model: str
    category: str
    quantity: float | None
    precision: str
    unit: str
    identity: str
    condition: str
    photo_count: int
    usage: UsageCode | None
    usage_label: str | None
    open_missing: bool


class AuditChild(WireModel):
    id: str
    name: str
    code: str
    archived: bool
    auditable_count: int


class AuditPlan(WireModel):
    location_id: str
    name: str
    code: str
    path: list[str]
    archived: bool
    system_type: str | None
    auditable: bool
    blocked_reason: str | None
    warnings: list[AuditWarning]
    scope: str
    qr_query: str
    resident_count: int
    expected: list[ExpectedItem]
    open_findings: list[MissingFinding | PendingFinding]
    children: list[AuditChild]
    idle_candidates: list[IdleCandidate]
    last_audit: AuditBrief | None
    due: bool
    due_reason: str
    interval_days: int | None
    change_count: int
    next_due_at: str | None
    recent: list[AuditBrief]


class DueLocation(WireModel):
    location_id: str
    name: str
    code: str
    path: list[str]
    archived: bool
    due: bool
    due_reason: str
    interval_days: int
    change_count: int
    next_due_at: str | None
    resident_count: int
    open_missing_count: int
    last_completed_at: str | None


class DueLocations(WireModel):
    rule: dict[str, int]
    locations: list[DueLocation]


class FindingsResult(WireModel):
    findings: list[LocatedFinding]


class RecordedLine(WireModel):
    item_id: str
    name: str
    result: AuditResult
    note: str
    usage: UsageCode | None
    usage_label: str | None
    usage_changed: bool
    history_id: int | None


class RecordedExtra(WireModel):
    name: str
    note: str
    observation_id: str
    item_id: str | None
    intake: str


class AuditRecorded(WireModel):
    id: str
    location_id: str
    status: str
    reason: str
    interval_days: int
    change_count: int
    completed_at: str
    next_due_at: str
    counts: dict[str, int]
    lines: list[RecordedLine]
    extras: list[RecordedExtra]
    idle_candidates: list[IdleCandidate]
    closed_finding_ids: list[int]
    stale_finding_ids: list[int]
    warnings: list[AuditWarning]


class AuditReverted(WireModel):
    id: str
    audit_id: str
    location_id: str
    reverted: bool
    reason: str
    disposed_item_ids: list[str]
    restored_usage_item_ids: list[str]
    reopened_finding_ids: list[int]


class FoundItemPlaced(WireModel):
    id: str
    finding_id: int
    item_id: str
    name: str
    from_location_id: str
    location_id: str
    moved: bool
    version: int
    closed_finding_ids: list[int]
    reason: str
    warnings: list[AuditWarning]
    history_id: int | None = None


class IdleDecision(WireModel):
    id: str
    item_id: str
    name: str
    location_id: str
    action: IdleActionCode
    action_label: str
    condition: str
    notes: str
    version: int
    history_id: int | None
    reason: str
