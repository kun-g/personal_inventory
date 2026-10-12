"""Showcase candidates, selection and processing snapshots."""
from typing import Literal

from pydantic import JsonValue, RootModel
from inventory.schema import WireModel, ReasonRequest, VersionRequest, HistoryEntry
from inventory.jobs.schema import JobFailure, JobReference


class AddCandidate(ReasonRequest):
    kind: Literal['reference', 'generated']
    photo_id: str
    official_source: JsonValue = None
    order_source: JsonValue = None
    source_url: JsonValue = None
    image_url: JsonValue = None
    source: JsonValue = None
    generation_requested_by_user: JsonValue = None
    note: str = ''


class SelectShowcase(VersionRequest):
    confirmed_by_user: bool
    kind: Literal['reference', 'generated', 'cutout', 'original']
    # One is used depending on kind, the other is ignored.
    candidate_id: JsonValue = None
    photo_id: JsonValue = None


class RetryShowcase(ReasonRequest):
    photo_id: str


class ShowcaseJob(JobFailure):
    photo_id: str
    status: str
    attempts: int
    result: dict[str, JsonValue]
    background: str | None = None
    started_at: float | None = None
    job: JobReference | None = None


class ShowcaseCandidate(WireModel):
    id: str
    item_id: str
    kind: str
    photo_id: str
    source_url: str | None
    image_url: str | None
    source: str
    note: str
    created_at: str
    label: str
    status: str
    url: str


class OriginalOption(WireModel):
    kind: str
    photo_id: str
    label: str
    status: str
    url: str


class CutoutOption(WireModel):
    kind: str
    photo_id: str
    label: str
    job: ShowcaseJob
    available: bool
    preview_status: str
    url: str
    showcase_url: str


class Showcase(WireModel):
    item_id: str
    kind: str
    photo_id: str | None
    candidate_id: str | None
    version: int
    confirmed_by_user: bool
    updated_at: str
    background: str
    url: str | None
    resolved_kind: str
    label: str
    source_url: str | None
    fallback: bool
    showcase_url: str | None


class ShowcasesResult(RootModel[list[Showcase]]):
    pass


class ShowcaseView(WireModel):
    item_id: str
    current: Showcase
    candidates: list[ShowcaseCandidate | OriginalOption | CutoutOption]
    history: list[HistoryEntry]
