"""HTTP adapter for one-frame live hints and chunked live recordings."""
from contextlib import contextmanager
import hashlib
import threading
import time
import uuid
from pathlib import Path

from flask import jsonify, request

from inventory.activity import event as activity_event
from inventory.errors import DomainError
from inventory.live.gate import HintGate, client_rate_key
from inventory.live.media import assemble
from inventory.live.model import HINT_TIMEOUT_SECONDS, configured_live_model
from inventory.live.recordings import (
    MAX_SEGMENT_BYTES, RECORDING_MISSING, AcceptSegment, LinkBatch, PlanFinish, RetryBackfill,
    StartRecording, StoreAssembly, load, media_family, sniff_media,
)
from inventory.live.service import MAX_HINT_BYTES, describe
from inventory.operations import apply
from inventory.values import identifier
from operation_http import context as operation_context, json_body, response as operation_response


_SEGMENT_LOCKS = {}
_SEGMENT_GUARD = threading.Lock()


@contextmanager
def _segment_lock(recording_id):
    """One lock per in-flight recording. Idle locks leave the table."""
    with _SEGMENT_GUARD:
        lock, count = _SEGMENT_LOCKS.get(recording_id, (threading.Lock(), 0))
        _SEGMENT_LOCKS[recording_id] = (lock, count + 1)
    try:
        with lock:
            yield
    finally:
        with _SEGMENT_GUARD:
            lock, count = _SEGMENT_LOCKS[recording_id]
            if count == 1:
                del _SEGMENT_LOCKS[recording_id]
            else:
                _SEGMENT_LOCKS[recording_id] = (lock, count - 1)


def _recording_id(value):
    try:
        return identifier(value)
    except DomainError:
        raise DomainError('invalid', '录像编号无效') from None


def install(app):
    app.live_gate = HintGate()
    app.live_model = configured_live_model()
    app.live_timeout = HINT_TIMEOUT_SECONDS

    @app.post('/api/live/hints')
    def live_hint():
        key = client_rate_key(request.remote_addr, request.headers)
        generation = app.live_gate.acquire(key)
        try:
            upload = request.files.get('frame')
            data = upload.read(MAX_HINT_BYTES + 1) if upload is not None else b''
            context = request.form.get('context') or ''
            started = time.perf_counter()
            result = describe(
                app.db(), data, model=app.live_model, timeout=app.live_timeout, context=context)
            _hint_event(app, result, started)
            return jsonify(result)
        finally:
            app.live_gate.release(key, generation)

    @app.post('/api/live/recordings')
    def start_live_recording():
        body = json_body()
        if not body.get('id'):
            body['id'] = str(uuid.uuid4())
        return operation_response(apply(operation_context(), StartRecording(body)))

    @app.get('/api/live/recordings/<recording_id>')
    def get_live_recording(recording_id):
        return jsonify(load(app.db(), _recording_id(recording_id)))

    @app.post('/api/live/recordings/<recording_id>/segments')
    def upload_live_segment(recording_id):
        recording_id = _recording_id(recording_id)
        sequence = _sequence(request.form.get('sequence'))
        upload = request.files.get('segment')
        data = upload.read(MAX_SEGMENT_BYTES + 1) if upload is not None else b''
        if len(data) > MAX_SEGMENT_BYTES:
            raise DomainError('payload_too_large', '单个录像片段不能超过 10 MB')
        if not data:
            raise DomainError('invalid', '片段是空的')
        family = media_family(upload.mimetype if upload is not None else '') or sniff_media(data)
        if not family:
            raise DomainError('invalid', '无法识别视频格式')
        digest = hashlib.sha256(data).hexdigest()
        extension = 'mp4' if family == 'video/mp4' else 'webm'
        stored_name = f'{recording_id}/segments/{sequence:06d}.{extension}'
        path = _segment_path(app.config['DATA_DIR'], stored_name)
        created = False
        with _segment_lock(recording_id):
            if app.db().execute('SELECT 1 FROM live_recordings WHERE id=?', (recording_id,)).fetchone() is None:
                raise DomainError('not_found', RECORDING_MISSING)
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if path.is_file():
                if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    raise DomainError('invalid_state', '这一段的内容和已收到的不同')
            else:
                partial = path.with_name(path.name + '.partial')
                partial.write_bytes(data)
                partial.chmod(0o600)
                partial.replace(path)
                created = True
            try:
                result = apply(operation_context(), AcceptSegment({
                    'sequence': sequence,
                    'sha256': digest,
                    'byte_size': len(data),
                    'content_type': family,
                    'stored_name': stored_name,
                }, target=recording_id))
            except Exception:
                if created:
                    path.unlink(missing_ok=True)
                raise
        return operation_response(result)

    @app.post('/api/live/recordings/<recording_id>/end')
    def end_live_recording(recording_id):
        recording_id = _recording_id(recording_id)
        body = json_body()
        count = body.get('segment_count')
        incomplete = body.get('incomplete') is True
        with _segment_lock(recording_id):
            ctx = operation_context()
            for _attempt in range(2):
                plan = apply(ctx, PlanFinish(
                    {'segment_count': count, 'incomplete': incomplete}, target=recording_id))
                if plan.value.get('assemble') is not True:
                    return _finish_response(app, recording_id, plan)
                outcome = assemble(app.config['DATA_DIR'], plan.value)
                stored = apply(operation_context(), StoreAssembly({
                    'segment_count': count,
                    'digest': plan.value['digest'],
                    'ok': outcome.ok,
                    'duration_seconds': outcome.duration,
                    'error': outcome.error,
                    'video_relpath': outcome.video_relpath,
                }, target=recording_id))
                if not stored.value.get('stale'):
                    return _finish_response(app, recording_id, stored)
            stored.value.pop('stale', None)
            return _finish_response(app, recording_id, stored)

    @app.post('/api/live/recordings/<recording_id>/batch')
    def link_live_recording(recording_id):
        body = json_body()
        payload = {'batch_id': body.get('batch_id')}
        if 'captures' in body:
            payload['captures'] = body['captures']
        return operation_response(apply(
            operation_context(), LinkBatch(payload, target=_recording_id(recording_id))))

    @app.post('/api/live/recordings/<recording_id>/backfill')
    def retry_live_backfill(recording_id):
        json_body()
        return operation_response(apply(
            operation_context(), RetryBackfill({}, target=_recording_id(recording_id))))


def _finish_response(app, recording_id, result):
    value = result.value if isinstance(result.value, dict) else {}
    error = value.get('error') if isinstance(value.get('error'), str) else ''
    if '/' in error or 'live-recordings' in error:
        error = ''
    status = value.get('status') if isinstance(value.get('status'), str) else ''
    activity_event(app.config['DATA_DIR'], 'live.recording.end', recording_id=recording_id,
                   status=status, error=error[:180])
    return operation_response(result)


def _hint_event(app, result, started):
    elapsed = int(round((time.perf_counter() - started) * 1000))
    raw = request.form.get('recording_id') or ''
    try:
        recording_id = identifier(raw) if raw else ''
    except DomainError:
        recording_id = ''
    name = result.get('name') if isinstance(result, dict) and isinstance(result.get('name'), str) else ''
    fields = dict(name=name[:80], same_item=bool(result.get('same_item')),
                  captured=bool(result.get('capture_suggested')), ms=elapsed)
    if recording_id:
        fields['recording_id'] = recording_id
    activity_event(app.config['DATA_DIR'], 'live.hint', **fields)


def _sequence(value):
    if not isinstance(value, str) or not value.isdigit() or value.startswith('0'):
        raise DomainError('invalid', '片段序号无效')
    sequence = int(value)
    if sequence < 1:
        raise DomainError('invalid', '片段序号无效')
    return sequence


def _segment_path(data_dir, stored_name):
    root = (Path(data_dir) / 'live-recordings').resolve()
    path = (root / stored_name).resolve()
    if root not in path.parents:
        raise DomainError('invalid', '片段路径无效')
    return path
