"""Recognition snapshots retain provider extensions and optional job metadata."""
from pydantic import JsonValue, RootModel
from inventory.jobs.schema import JobFailure, JobReference
from inventory.schema import ReasonRequest


class RequestRecognition(ReasonRequest):
    retry: JsonValue = False


class RecognitionResult(JobFailure):
    id: str
    item_id: str
    version: int
    status: str
    candidate: dict[str, JsonValue] | None
    model: str
    created_at: str
    updated_at: str
    # Dedicated agent responses and historic receipts predate this field.
    job: JobReference | None = None


class RecognitionStatus(RootModel[RecognitionResult | None]):
    pass
