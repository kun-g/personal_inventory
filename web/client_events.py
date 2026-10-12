"""Client event intake. The browser batches a few short facts; nothing else is kept."""
from datetime import datetime, timedelta
import json
import threading
import time
import uuid

from flask import jsonify, request

from inventory.activity import TEXT_LIMIT, append, contains_secret, leaks_secret, parse_time, visible_text
from inventory.errors import DomainError
from inventory.live.gate import client_rate_key


MAX_BATCH = 20
MAX_EVENT_CHARS = 800
MAX_BODY = 32_000
WINDOW_SECONDS = 60
MAX_PER_WINDOW = 120
RATE_MESSAGE = '事件上报过于频繁，请稍后再试'
KINDS = frozenset({
    'live.finish_click', 'live.next', 'live.capture', 'live.switch',
    'live.record_state', 'live.error', 'page.hidden', 'page.visible',
})
_TEXT = {'message': TEXT_LIMIT, 'name': 80, 'status': 80}


class EventLimiter:
    """A short per-client cap. Idle keys are dropped so the table cannot grow forever."""

    def __init__(self, *, clock=None, limit=MAX_PER_WINDOW, window=WINDOW_SECONDS):
        self.clock = clock or time.monotonic
        self.limit = limit
        self.window = window
        self._lock = threading.Lock()
        self._hits = {}

    def allow(self, client_key):
        now = self.clock()
        with self._lock:
            self._prune(now)
            recent = [stamp for stamp in self._hits.get(client_key, []) if now - stamp < self.window]
            if len(recent) >= self.limit:
                self._hits[client_key] = recent
                return False
            recent.append(now)
            self._hits[client_key] = recent
            return True

    def _prune(self, now):
        for key in list(self._hits):
            recent = [stamp for stamp in self._hits[key] if now - stamp < self.window]
            if recent:
                self._hits[key] = recent
            else:
                del self._hits[key]


def install(app):
    app.client_event_limiter = EventLimiter()

    @app.post('/api/client-events')
    def client_events():
        request.max_content_length = MAX_BODY
        if request.content_length is not None and request.content_length > MAX_BODY:
            raise DomainError('payload_too_large', '事件上报过大')
        if not app.client_event_limiter.allow(client_rate_key(request.remote_addr, request.headers)):
            raise DomainError('rate_limited', RATE_MESSAGE)
        payload = request.get_json(silent=True)
        return jsonify(ingest(app.config['DATA_DIR'], payload))


def ingest(data_dir, payload, *, now=None):
    if not isinstance(payload, dict) or not isinstance(payload.get('events'), list):
        raise DomainError('invalid', '事件格式无效')
    events = payload['events']
    if len(events) > MAX_BATCH:
        raise DomainError('invalid', '一次最多上报 20 条事件')
    moment = now or datetime.now().astimezone()
    accepted = dropped = 0
    for item in events:
        try:
            clean = clean_client_event(item, now=moment)
            if clean is None:
                dropped += 1
                continue
            append(data_dir, 'client', clean, moment=moment)
        except ValueError:
            dropped += 1
            continue
        accepted += 1
    return {'accepted': accepted, 'dropped': dropped}


def clean_client_event(item, *, now):
    if not isinstance(item, dict):
        return None
    try:
        raw = json.dumps(item, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return None
    if len(raw) > MAX_EVENT_CHARS or contains_secret(raw) or leaks_secret(raw):
        return None
    kind = item.get('kind')
    if kind not in KINDS:
        return None
    recording_id = _uuid(item.get('recording_id', ''))
    batch_id = _uuid(item.get('batch_id', ''))
    if recording_id is None or batch_id is None:
        return None
    record = {'kind': kind, 'time': _event_time(item.get('time'), now), 'received_at': _iso(now)}
    if recording_id:
        record['recording_id'] = recording_id
    if batch_id:
        record['batch_id'] = batch_id
    for key, limit in _TEXT.items():
        value = item.get(key, '')
        if not isinstance(value, str) or not value:
            continue
        if leaks_secret(value):
            return None
        record[key] = visible_text(value)[:limit]
    if contains_secret(json.dumps(record, ensure_ascii=False)):
        return None
    pending = item.get('pending')
    if type(pending) is int and not isinstance(pending, bool) and 0 <= pending <= 10000:
        record['pending'] = pending
    return record


def _uuid(value):
    if value in ('', None):
        return ''
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _event_time(value, now):
    parsed = parse_time(value) if isinstance(value, str) else None
    if parsed is None:
        return _iso(now)
    if parsed - now > timedelta(minutes=5) or now - parsed > timedelta(days=2):
        return _iso(now)
    return _iso(parsed)


def _iso(moment):
    return moment.astimezone().isoformat(timespec='milliseconds')
