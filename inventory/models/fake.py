"""Deterministic VisionModel for tests: text/JSON, ordered replies, photo rules or a handler."""
from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path


_UNSET = object()


@dataclass(frozen=True)
class Call:
    images: tuple[Path, ...]
    prompt: str
    max_tokens: int


class FakeVisionModel:
    def __init__(self, response=_UNSET, *, responses=None, by_photo=None, name='fake-vision'):
        self.name = name
        self.response = response
        self.responses = deque(responses) if responses is not None else None
        self.by_photo = by_photo
        self.calls = []
        # A background job can catch the AssertionError; tests/conftest.py fails the test on these.
        self.misuses = []

    def complete(self, images, prompt, *, max_tokens):
        self.calls.append(Call(tuple(images), prompt, max_tokens))
        if self.responses is not None:
            if not self.responses:
                self._misuse('FakeVisionModel responses exhausted')
            value = self.responses.popleft()
        elif self.by_photo is not None:
            value = self.by_photo[tuple(Path(p).name for p in images)]
        else:
            value = self.response
        if callable(value):
            value = value(images, prompt, max_tokens)
        if isinstance(value, BaseException):
            raise value
        if value is _UNSET:
            self._misuse('FakeVisionModel needs an explicit response')
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    def _misuse(self, reason):
        self.misuses.append(reason)
        raise AssertionError(reason)
