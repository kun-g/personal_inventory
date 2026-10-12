"""Application dependencies for a write; no framework objects enter the kernel."""
from dataclasses import dataclass, field
from typing import Callable
from pathlib import Path
from inventory.models import VisionModel, configured_model


@dataclass
class Context:
    conn: object
    actor: str = 'web'
    photo_exists: Callable | None = None
    photo_origin: Callable | None = None
    require_user_photo: Callable | None = None
    enqueue_recognition: Callable | None = None
    jobs: object = None
    notifications: dict = field(default_factory=dict)
    showcase_view: Callable | None = None
    showcase_candidate_view: Callable | None = None
    showcase_background: Callable | None = None
    photo_state: Callable | None = None
    merge_attribute_history: Callable | None = None
    present: Callable | None = None
    model: VisionModel = field(default_factory=configured_model)
    data_dir: Path | None = None
    _pending: set = field(default_factory=set, init=False)
    _events: list = field(default_factory=list, init=False)
    _operation_id: str | None = field(default=None, init=False)
    _audit_reason: str | None = field(default=None, init=False)

    def _notify(self, kind):
        self._pending.add(kind)

    def record_event(self, kind, **fields):
        """Queue a domain event. apply writes it only after the transaction commits."""
        self._events.append((kind, dict(fields)))
