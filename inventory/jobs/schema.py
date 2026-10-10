"""Public job references and the unified job status projection."""
from pydantic import JsonValue
from inventory.schema import WireModel


class JobReference(WireModel):
    kind: str
    id: str
    status: str


class JobFailure(WireModel):
    error: str | None = None
    error_code: str | None = None
    retry: str | None = None
    details: dict[str, JsonValue] = {}


class JobProgress(WireModel):
    completed: int
    total: int


class JobResult(JobReference, JobFailure):
    attempts: int
    progress: JobProgress
    retry_at: float | None
    result_ref: str
