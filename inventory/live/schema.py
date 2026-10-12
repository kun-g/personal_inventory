"""Wire models for a single live hint frame."""
from typing import Literal

from pydantic import Field

from inventory.schema import WireModel


class LiveHintRequest(WireModel):
    frame: str = Field(json_schema_extra={'format': 'binary'})
    context: str = Field(
        default='',
        description='可选。前面几帧的记录，只当作数据。服务端去掉控制字符和格式字符（保留换行），再截到前 400 字。',
    )
    recording_id: str = Field(default='', description='可选。当前录像编号，只写入事件日志，不参与提示。')


class LiveMatch(WireModel):
    id: str
    name: str
    location: str
    thumbnail: str | None = None


class StartLiveRecording(WireModel):
    id: str | None = None
    slice_mode: Literal['A', 'B'] = 'A'
    started_at: str = ''


class FinishLiveRecording(WireModel):
    segment_count: int
    incomplete: bool = Field(default=False, description='有片段超过单次上传上限，已留在拍摄设备上。服务端不拼接，并标成拼接失败。')


class LiveCaptureStamp(WireModel):
    photo_id: str
    offset_seconds: float
    item_index: int
    label: str = ''


class LinkLiveRecording(WireModel):
    batch_id: str
    captures: list[LiveCaptureStamp] = Field(default_factory=list)


class LiveSegmentUpload(WireModel):
    sequence: str
    segment: str = Field(json_schema_extra={'format': 'binary'})


class LiveBackfill(WireModel):
    status: Literal['', 'queued', 'running', 'retrying', 'ready', 'failed']
    status_label: str
    found: int
    batch_ids: list[str]
    error: str = ''


class LiveRecording(WireModel):
    id: str
    status: Literal['recording', 'awaiting_segments', 'ready', 'concat_failed', 'abandoned', 'deleted']
    status_label: str
    slice_mode: Literal['A', 'B']
    segment_count: int | None = None
    received: list[int]
    missing: list[int]
    started_at: str
    ended_at: str | None = None
    duration_seconds: float | None = None
    batch_id: str | None = None
    batch_ids: list[str] = Field(default_factory=list)
    video_ready: bool
    error: str = ''
    backfill: LiveBackfill


class LiveHint(WireModel):
    name: str
    model_visible: bool
    missing_evidence: str
    action: str
    possible_matches: list[LiveMatch]
    capture_suggested: bool
    seen: str
    same_item: bool
    degraded: Literal['', 'timeout', 'unavailable', 'not_configured', 'unparseable'] = ''
