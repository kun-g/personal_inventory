"""Turn one JPEG frame into a hint. The frame stays in memory and is not stored."""
import io
import json
import re
import sys
import threading
import unicodedata

from PIL import Image

from inventory.errors import DomainError
from inventory.items.service import find_similar_items
from inventory.live.prompt import MAX_TOKENS, prompt_for, sanitize_context
from inventory.models.errors import ModelError

MAX_HINT_BYTES = 512 * 1024
MAX_HINT_EDGE = 640
_NAME_LIMIT = 40
_FIELD_LIMIT = 80
_SEEN_LIMIT = 15
RETAKE_LIMIT = 3
FALLBACK_ACTION = '够用了，可以换下一件，信息不全的回头补'
_STREAK = re.compile(r'(?:^|\n)连续补拍：(\d{1,2})(?!\d)')


def _clip(value, limit):
    if isinstance(value, list):
        value = '、'.join(item.strip() for item in value if isinstance(item, str) and item.strip())
    if not isinstance(value, str):
        return ''
    return value.strip()[:limit]


def _plain(value, limit):
    """Seen text is echoed into the next prompt, so control characters cannot ride along."""
    if isinstance(value, list):
        value = '、'.join(item.strip() for item in value if isinstance(item, str) and item.strip())
    if not isinstance(value, str):
        return ''
    kept = [char for char in value if unicodedata.category(char) not in ('Cc', 'Cf')]
    return ''.join(kept).strip()[:limit]


def retake_streak(context):
    match = _STREAK.search(context or '')
    if not match:
        return 0
    return int(match.group(1))


def _empty(action, degraded):
    return {
        'name': '',
        'model_visible': False,
        'missing_evidence': '',
        'action': action,
        'possible_matches': [],
        'capture_suggested': False,
        'seen': '',
        'same_item': False,
        'degraded': degraded,
    }


# Live overlay copy. Recognition messages.json stays on the recognition path.
LIVE_ACTIONS = {
    'timeout': '这一帧超时了，已跳过',
    'not_configured': '缺少云端模型密钥，这一帧已跳过',
    'truncated': '这一帧的提示被截断了，已跳过',
    'unparseable': '这一帧没看清，已跳过',
    'unavailable': '这一帧暂时无法识别，已跳过',
}


def _log_model_degrade(problem):
    """One stderr line: ModelError code and reason. No image, prompt, key, or body."""
    if not isinstance(problem, ModelError):
        return
    reason = problem.details.get('reason') if isinstance(problem.details, dict) else ''
    if not isinstance(reason, str):
        reason = ''
    reason = ' '.join(reason.split())
    print(f'live hint degraded: {problem.code} {reason}', file=sys.stderr)


def _degraded(problem):
    _log_model_degrade(problem)
    if problem == 'timeout':
        return _empty(LIVE_ACTIONS['timeout'], 'timeout')
    if isinstance(problem, ModelError) and problem.details.get('reason') == 'not_configured':
        return _empty(LIVE_ACTIONS['not_configured'], 'not_configured')
    if isinstance(problem, ModelError) and problem.details.get('reason') == 'truncated':
        return _empty(LIVE_ACTIONS['truncated'], 'unavailable')
    if isinstance(problem, ModelError):
        return _empty(LIVE_ACTIONS['unavailable'], 'unavailable')
    if problem == 'unparseable':
        return _empty(LIVE_ACTIONS['unparseable'], 'unparseable')
    return _empty(LIVE_ACTIONS['unavailable'], 'unavailable')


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


class _MemoryJPEG:
    """Frame bytes for AnthropicVisionModel.complete, which only calls read_bytes()."""

    def __init__(self, data):
        self._data = data

    def read_bytes(self):
        return self._data


def _ask(model, image, timeout, context):
    outcome = {}
    prompt = prompt_for(context)

    def run():
        try:
            outcome['text'] = model.complete([image], prompt, max_tokens=MAX_TOKENS)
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


def _json_object(text):
    """Read one JSON object from a live hint, including a lead-in or a fence."""
    if not isinstance(text, str):
        raise TypeError
    source = text
    opening = text.find('```')
    if opening >= 0:
        body = text[opening + 3:]
        closing = body.rfind('```')
        if closing >= 0:
            body = body[:closing]
        source = body
    start = source.find('{')
    if start < 0:
        raise json.JSONDecodeError('no object', source, 0)
    value, _end = json.JSONDecoder().raw_decode(source, start)
    return value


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
        'seen': _plain(payload.get('seen'), _SEEN_LIMIT),
        'same_item': payload.get('same_item') is True,
        'degraded': '',
    }


def _apply_fallback(result, context):
    """After three retake prompts for this item, stop asking and let the user move on."""
    if result.get('degraded') or retake_streak(context) < RETAKE_LIMIT:
        return result
    if not result.get('missing_evidence') and not result.get('action'):
        return result
    return {
        **result,
        'missing_evidence': '',
        'action': FALLBACK_ACTION,
        'capture_suggested': True,
    }


def describe(conn, data, *, model, timeout, context=''):
    """Return a hint dict. The JPEG stays in memory; model failures degrade."""
    frame = read_frame(data)
    remembered = sanitize_context(context)
    text, problem = _ask(model, _MemoryJPEG(frame), timeout, remembered)
    if problem is not None:
        return _degraded(problem)
    try:
        payload = _json_object(text or '')
    except (json.JSONDecodeError, TypeError, AttributeError):
        return _degraded('unparseable')
    return _apply_fallback(_normalize(payload, conn), remembered)
