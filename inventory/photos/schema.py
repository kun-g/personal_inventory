"""Photo transport models; decoding and provenance rules remain in the service."""
from pydantic import Field, RootModel
from inventory.schema import WireModel
from inventory.jobs.schema import JobFailure, JobReference


class PhotoFile(RootModel[str]):
    root: str = Field(json_schema_extra={'format': 'binary'}, description='Original image bytes, a generated preview/cutout, or an SVG processing placeholder. File MIME type follows the filename.')


class UploadPhoto(WireModel):
    photo: str = Field(json_schema_extra={'format': 'binary'})


class UploadedPhoto(WireModel):
    id: str
    original: str
    job: JobReference


class PhotoStatus(JobFailure):
    id: str
    status: str


class PhotoStatuses(RootModel[list[PhotoStatus]]):
    pass


class RetryPhotoResult(WireModel):
    ok: bool
    job: JobReference | None
