"""Turn one JPEG frame into a hint. The frame is not stored."""
import io
import json
import os
import tempfile
import threading
from pathlib import Path

from PIL import Image

from inventory.errors import DomainError
from inventory.items.service import find_similar_items
from inventory.live.prompt import MAX_TOKENS, PROMPT
from inventory.models.errors import ModelError, message_for
from inventory.models.vision import parse_json_text

MAX_HINT_BYTES = 512 * 1024
MAX_HINT_EDGE = 640
_NAME_LIMIT = 40
_FIELD_LIMIT = 80


def _clip(value, limit):
    if isinstance(value, list):
        value = '、'.join(item.strip() for item in value if isinstance(item, str) and item.strip())
    if not isinstance(value, str):
        return ''
    return value.strip()[:limit]


def _empty(action, degraded):
    return {
        'name': '',
        'model_visible': False,
        'missing_evidence': '',
        'action': action,
        'possible_matches': [],
        'capture_suggested': False,
        'degraded': degraded,
    }


def _degraded(problem):
    if problem == 'timeout':
        return _empty('这一帧超时了，已跳过', 'timeout')
    if isinstance(problem, ModelError) and problem.details.get('reason') == 'not_configured':
        return _empty(message_for('not_configured'), 'not_configured')
    if isinstance(problem, ModelError):
        return _empty(message_for(problem.details.get('reason') or 'unknown'), 'unavailable')
    if problem == 'unparseable':
        return _empty(message_for('unparseable'), 'unparseable')
    return _empty(message_for('unknown'), 'unavailable')


def read_frame(data):
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise DomainError('invalid', '请发送一张 JPEG 画面')
    if not data.startswith(b'\xff\xd8'):
        raise DomainError('invalid', '提示画面需要 JPEG')
    if len(data) > MAX_HINT_BYTES:
        raise DomainError('payload_too_large', '提示画面请使用低分辨率 JPEG')
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
    except (OSError, ValueError):
        raise DomainError('invalid', '提示画面无法读取') from None
    if max(width, height) > MAX_HINT_EDGE:
        raise DomainError('payload_too_large', '提示画面请使用低分辨率 JPEG')
    return bytes(data)


def _ask(model, path, timeout):
    outcome = {}

    def run():
        try:
            outcome['text'] = model.complete([path], PROMPT, max_tokens=MAX_TOKENS)
        except Exception as exc:
            outcome['error'] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        return None, 'timeout'
    if 'error' in outcome:
        return None, outcome['error']
    return outcome.get('text'), None


def _normalize(payload, conn):
    if not isinstance(payload, dict):
        return _degraded('unparseable')
    name = _clip(payload.get('name'), _NAME_LIMIT)
    model = _clip(payload.get('model'), _NAME_LIMIT)
    model_visible = payload.get('model_visible') is True and bool(model)
    missing = _clip(payload.get('missing_evidence'), _FIELD_LIMIT)
    action = _clip(payload.get('action'), _FIELD_LIMIT)
    capture = payload.get('capture_suggested') is True
    return {
        'name': name,
        'model_visible': model_visible,
        'missing_evidence': missing,
        'action': action,
        'possible_matches': find_similar_items(conn, name=name, model=model, limit=3),
        'capture_suggested': capture,
        'degraded': '',
    }


def describe(conn, data, *, model, timeout):
    """Return a hint dict. Model failures degrade; the JPEG is deleted before returning."""
    frame = read_frame(data)
    fd, name = tempfile.mkstemp(suffix='.jpg')
    path = Path(name)
    try:
        os.write(fd, frame)
        os.close(fd)
        fd = None
        text, problem = _ask(model, path, timeout)
        if problem is not None:
            return _degraded(problem)
        try:
            payload = parse_json_text(text or '')
        except (json.JSONDecodeError, TypeError, AttributeError):
            return _degraded('unparseable')
        return _normalize(payload, conn)
    finally:
        if fd is not None:
            os.close(fd)
        path.unlink(missing_ok=True)
