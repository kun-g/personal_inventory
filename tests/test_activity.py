"""Request logs, domain events, client reports, retention and the timeline."""
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

from PIL import Image

from app import create_app
from inventory.activity import RETENTION_DAYS, append, render_timeline
from inventory.live.intake import organize
from inventory.models.fake import FakeVisionModel
from web.client_events import ingest


H = {'X-Inventory-Client': 'web'}
TZ = timezone(timedelta(hours=8))
HINT = {
    'name': '读写器', 'model': 'PN532', 'model_visible': True, 'missing_evidence': '铭牌',
    'action': '翻过来拍铭牌', 'capture_suggested': True, 'seen': '正面', 'same_item': True,
}


def uid():
    return str(uuid.uuid4())


def at(day):
    return datetime(day.year, day.month, day.day, 12, tzinfo=TZ)


def jpeg():
    raw = io.BytesIO()
    Image.new('RGB', (8, 8), (1, 2, 3)).save(raw, 'JPEG', quality=50)
    return raw.getvalue()


def logs(data):
    folder = Path(data) / 'logs'
    return ''.join(path.read_text(encoding='utf-8') for path in sorted(folder.glob('*.jsonl'))) if folder.is_dir() else ''


def test_request_log_keeps_a_template_and_drops_secrets(tmp_path):
    password = 's3cret-token'
    cookie = 'super-secret-cookie'
    app = create_app(tmp_path / 'data', password=password, testing=True)
    client = app.test_client()
    client.set_cookie('session', cookie)
    response = client.post('/api/login', json={'password': password}, headers=H)
    assert response.status_code == 200
    text = logs(app.config['DATA_DIR'])
    assert password not in text and cookie not in text
    assert '"path":"/api/login"' in text
    assert '"session":' in text and '"client":"web"' in text
    row = json.loads([line for line in text.splitlines() if '"/api/login"' in line][0])
    assert set(row) >= {'time', 'method', 'path', 'status', 'ms', 'bytes_in', 'bytes_out', 'session', 'client'}
    assert 'body' not in row and row['session'] != cookie


def test_segment_requests_are_compact_and_hints_omit_the_picture(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    app.live_model = FakeVisionModel(HINT)
    http = app.test_client()
    assert http.post('/api/login', json={'password': 'test'}, headers=H).status_code == 200
    picture = jpeg()
    marker = 'MARKER-NOT-A-PHOTO'
    recording = uid()
    started = http.post('/api/live/recordings', json={'id': recording, 'slice_mode': 'A', 'started_at': ''}, headers=H)
    assert started.status_code == 201
    blob = b'\x1a\x45\xdf\xa3' + marker.encode() + picture
    uploaded = http.post(
        f'/api/live/recordings/{recording}/segments',
        data={'sequence': '1', 'segment': (io.BytesIO(blob), 'segment.webm')}, headers=H)
    assert uploaded.status_code == 200
    hinted = http.post('/api/live/hints', data={
        'frame': (io.BytesIO(picture), 'frame.jpg'),
        'recording_id': recording,
        'context': 'password=from-the-form',
    }, headers=H)
    assert hinted.status_code == 200
    text = logs(app.config['DATA_DIR'])
    assert marker not in text and 'password=from-the-form' not in text
    assert picture.hex() not in text and '/9j/' not in text
    segment = json.loads([line for line in text.splitlines() if '/segments"' in line][0])
    assert set(segment) == {'time', 'method', 'path', 'status', 'ms', 'bytes_in', 'recording_id'}
    assert segment['path'] == '/api/live/recordings/<recording_id>/segments'
    hint = json.loads([line for line in text.splitlines() if '"live.hint"' in line][0])
    assert hint['name'] == '读写器' and hint['same_item'] is True and hint['captured'] is True
    assert hint['recording_id'] == recording and 'frame' not in hint
    ended = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 2}, headers=H)
    assert ended.status_code == 200
    timeline = render_timeline(app.config['DATA_DIR'], recording_id=recording)
    assert timeline.index('  开始录像') < timeline.index('  片段') < timeline.index('  /end')


def test_daily_files_rotate_and_expire_after_30_days(tmp_path):
    today = datetime(2026, 10, 12, 12, tzinfo=TZ)
    expired = today - timedelta(days=RETENTION_DAYS)
    kept = today - timedelta(days=RETENTION_DAYS - 1)
    append(tmp_path, 'requests', {'method': 'GET', 'path': '/old', 'status': 200}, moment=expired)
    append(tmp_path, 'events', {'kind': 'live.hint', 'name': 'kept'}, moment=kept)
    append(tmp_path, 'client', {'kind': 'page.visible'}, moment=today)
    names = sorted(path.name for path in (tmp_path / 'logs').glob('*.jsonl'))
    assert f'requests-{expired.date().isoformat()}.jsonl' not in names
    assert f'events-{kept.date().isoformat()}.jsonl' in names
    assert f'client-{today.date().isoformat()}.jsonl' in names
    assert (tmp_path / 'logs').stat().st_mode & 0o077 == 0
    kept_file = tmp_path / 'logs' / f'events-{kept.date().isoformat()}.jsonl'
    assert kept_file.stat().st_mode & 0o077 == 0


def test_client_events_drop_secrets_and_oversized_batches(tmp_path):
    now = datetime(2026, 10, 12, 16, 30, tzinfo=TZ)
    recording = uid()
    result = ingest(tmp_path, {'events': [
        {'time': '2026-10-12T16:28:00+08:00', 'kind': 'live.capture', 'recording_id': recording, 'name': '笔'},
        {'kind': 'live.error', 'message': 'password=hunter2'},
        {'kind': 'live.error', 'message': 'data:image/jpeg;base64,/9j/aaaa'},
        {'kind': 'nope', 'message': '忽略'},
    ]}, now=now)
    assert result == {'accepted': 1, 'dropped': 3}
    text = logs(tmp_path)
    assert 'hunter2' not in text and '/9j/' not in text and '笔' in text
    try:
        ingest(tmp_path, {'events': [{'kind': 'page.visible'}] * 21}, now=now)
    except Exception as exc:
        assert exc.code == 'invalid'
    else:
        raise AssertionError('超限批次应被拒绝')


def test_timeline_merges_channels_since_a_local_time(tmp_path):
    recording = uid()
    other = uid()
    append(tmp_path, 'events', {
        'time': '2026-10-12T16:28:00+08:00', 'kind': 'live.recording.start',
        'recording_id': recording, 'slice_mode': 'A',
    }, moment=at(datetime(2026, 10, 12).date()))
    append(tmp_path, 'client', {
        'time': '2026-10-12T16:29:00+08:00', 'kind': 'live.capture',
        'recording_id': recording, 'name': '笔',
    }, moment=at(datetime(2026, 10, 12).date()))
    append(tmp_path, 'requests', {
        'time': '2026-10-12T16:31:00+08:00', 'method': 'POST',
        'path': '/api/live/recordings/<recording_id>/end', 'status': 200, 'ms': 4,
        'recording_id': recording,
    }, moment=at(datetime(2026, 10, 12).date()))
    append(tmp_path, 'events', {
        'time': '2026-10-12T16:40:00+08:00', 'kind': 'live.recording.start', 'recording_id': other,
    }, moment=at(datetime(2026, 10, 12).date()))
    text = render_timeline(tmp_path, recording_id=recording)
    assert '开始录像' in text and '抓拍' in text and '请求' in text and other not in text

    def stamp(value):
        return datetime.fromisoformat(value).astimezone().strftime('%H:%M:%S')

    assert text.index(stamp('2026-10-12T16:28:00+08:00')) < text.index(stamp('2026-10-12T16:29:00+08:00'))
    assert text.index(stamp('2026-10-12T16:29:00+08:00')) < text.index(stamp('2026-10-12T16:31:00+08:00'))
    later = render_timeline(tmp_path, since='2026-10-12T16:30:00+08:00')
    assert stamp('2026-10-12T16:28:00+08:00') not in later
    assert stamp('2026-10-12T16:31:00+08:00') in later and other in later


def test_organize_reports_backfill_stages_without_their_payloads(tmp_path, monkeypatch):
    seen = []

    def extract_to(*_args, **_kwargs):
        return {}

    def boom(*_args, **_kwargs):
        raise RuntimeError('transcript and /tmp/frame.jpg')

    monkeypatch.setattr('inventory.live.intake.extract_to', extract_to)
    monkeypatch.setattr('inventory.live.intake.saved_segments', lambda _out: [{'id': 'S01'}])
    monkeypatch.setattr('inventory.live.intake.classify_items', lambda *_args, **_kwargs: [{'name': '笔'}])
    organize(tmp_path / 'video.mp4', tmp_path / 'out', complete=lambda *_args, **_kwargs: '',
             on_stage=lambda stage, phase, **extra: seen.append((stage, phase, extra)))
    assert seen == [
        ('transcribe', 'start', {}), ('transcribe', 'end', {}),
        ('segment', 'start', {}), ('segment', 'end', {}),
        ('classify', 'start', {}), ('classify', 'end', {}),
    ]
    failed = []
    monkeypatch.setattr('inventory.live.intake.extract_to', boom)
    try:
        organize(tmp_path / 'video.mp4', tmp_path / 'out', complete=lambda *_args, **_kwargs: '',
                 on_stage=lambda stage, phase, **extra: failed.append((stage, phase, extra)))
    except RuntimeError:
        pass
    else:
        raise AssertionError('转写失败应继续抛出')
    assert failed[-1][0:2] == ('transcribe', 'fail')
    assert failed[-1][2] == {'error': 'RuntimeError'}
    assert 'frame.jpg' not in json.dumps(failed)


def test_naive_since_uses_the_server_local_time(tmp_path):
    append(tmp_path, 'events', {
        'time': '2026-10-12T16:30:00+08:00', 'kind': 'live.recording.start',
        'recording_id': uid(), 'slice_mode': 'A',
    }, moment=datetime(2026, 10, 12, 16, 30, tzinfo=TZ))
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env['TZ'] = 'Asia/Shanghai'

    def run(since):
        return subprocess.run(
            [sys.executable, 'manage.py', 'timeline', '--data', str(tmp_path), '--since', since],
            cwd=root, env=env, capture_output=True, text=True, check=False)

    found = run('2026-10-12 16:28')
    assert found.returncode == 0, found.stderr
    assert '开始录像' in found.stdout
    missed = run('2026-10-12 16:31')
    assert missed.returncode == 0, missed.stderr
    assert '开始录像' not in missed.stdout


def test_one_bad_client_event_does_not_fail_or_rewrite_the_batch(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    http = app.test_client()
    assert http.post('/api/login', json={'password': 'test'}, headers=H).status_code == 200
    response = http.post('/api/client-events', json={'events': [
        {'kind': 'page.hidden'},
        {'kind': 'live.error', 'message': 'cookie\n= cookie-secret-value'},
        {'kind': 'live.error', 'message': 'access_code=access-secret-value'},
        {'kind': 'live.error', 'message': 'token=token-secret-value'},
        {'kind': 'live.capture', 'name': '笔\x1b[2J\u202e尾'},
        {'kind': 'live.error', 'message': '见\u2028下一行'},
    ]}, headers=H)
    assert response.status_code == 200
    assert response.get_json() == {'accepted': 3, 'dropped': 3}
    text = logs(app.config['DATA_DIR'])
    assert text.count('"page.hidden"') == 1
    assert 'cookie-secret-value' not in text
    assert 'access-secret-value' not in text
    assert 'token-secret-value' not in text
    assert '\x1b' not in text and '\u202e' not in text and '\u2028' not in text
    assert '\\x1b' in text and '笔' in text and '尾' in text and '下一行' in text
    timeline = render_timeline(app.config['DATA_DIR'])
    assert '\x1b' not in timeline and '\u202e' not in timeline and '\u2028' not in timeline
    assert '\\x1b' in timeline and '下一行' in timeline


def test_control_characters_do_not_forge_or_drop_timeline_lines(tmp_path):
    name = '笔\n2026-10-12 16:31:00.000  /end  ready\u2028hidden\u0085\x1b[2J'
    append(tmp_path, 'events', {
        'time': '2026-10-12T16:30:00+08:00', 'kind': 'live.hint',
        'name': name, 'same_item': True, 'captured': False,
    }, moment=datetime(2026, 10, 12, 16, 30, tzinfo=TZ))
    raw = next((tmp_path / 'logs').glob('events-*.jsonl')).read_text(encoding='utf-8')
    assert raw.count('\n') == 1
    assert '\u2028' not in raw and '\u2029' not in raw and '\u0085' not in raw
    assert json.loads(raw)['name'] == name
    timeline = render_timeline(tmp_path)
    assert len(timeline.splitlines()) == 1
    assert '\x1b' not in timeline and '\u2028' not in timeline and '\u0085' not in timeline
    assert '\\x0a' in timeline and '\\u2028' in timeline and '\\x1b' in timeline
    assert '笔' in timeline and 'hidden' in timeline
    assert '帧提示' in timeline


def test_domain_events_are_written_only_after_commit(tmp_path):
    from inventory.commands import Command
    from inventory.context import Context
    from inventory.db import connect
    from inventory.operations import apply

    class Note(Command):
        kind = 'test.note'
        required_operation = False
        receipted = False

        def __init__(self, payload, *, fail=False):
            super().__init__(payload)
            self.fail = fail

        def _execute(self, ctx):
            ctx.record_event('live.hint', name='rollback-marker' if self.fail else 'committed-marker')
            if self.fail:
                raise RuntimeError('rollback')
            return {'ok': True}

    conn = connect(tmp_path / 'inventory.sqlite3')
    ctx = Context(conn, actor='cli', data_dir=tmp_path)
    try:
        apply(ctx, Note({}, fail=True))
    except RuntimeError:
        pass
    else:
        raise AssertionError('失败的写入应该回滚')
    assert 'rollback-marker' not in logs(tmp_path)
    apply(ctx, Note({}))
    assert 'committed-marker' in logs(tmp_path)
    conn.close()


def test_long_event_text_uses_one_limit(tmp_path):
    from inventory.activity import TEXT_LIMIT, event
    event(tmp_path, 'live.hint', name='笔' * (TEXT_LIMIT + 40), same_item=True, captured=False)
    record = json.loads(logs(tmp_path))
    assert len(record['name']) == TEXT_LIMIT
    assert record['name'] == '笔' * TEXT_LIMIT


def test_rejected_hint_log_does_not_read_the_upload(tmp_path, monkeypatch):
    from flask.wrappers import Request
    calls = []
    real = Request._load_form_data

    def spy(self):
        calls.append(self.path)
        return real(self)

    monkeypatch.setattr(Request, '_load_form_data', spy)
    app = create_app(tmp_path / 'data', password='test', testing=True)
    app.live_model = FakeVisionModel(HINT)
    clock = {'now': 10.0}
    app.live_gate.clock = lambda: clock['now']
    http = app.test_client()
    recording = uid()
    picture = jpeg()

    def form():
        return {'frame': (io.BytesIO(picture), 'frame.jpg'), 'recording_id': recording}

    denied = http.post('/api/live/hints', data=form(), headers=H)
    assert denied.status_code == 401
    forbidden = http.post('/api/live/hints', data=form())
    assert forbidden.status_code == 403
    assert calls == []
    text = logs(app.config['DATA_DIR'])
    assert recording not in text
    assert http.post('/api/login', json={'password': 'test'}, headers=H).status_code == 200
    generation = app.live_gate.acquire('127.0.0.1')
    before = len(calls)
    busy = http.post('/api/live/hints', data=form(), headers=H)
    assert busy.status_code == 429
    assert len(calls) == before
    assert recording not in logs(app.config['DATA_DIR'])
    app.live_gate.release('127.0.0.1', generation)
    clock['now'] += 3
    allowed = http.post('/api/live/hints', data=form(), headers=H)
    assert allowed.status_code == 200, allowed.json
    assert '/api/live/hints' in calls
    assert recording in logs(app.config['DATA_DIR'])


def test_client_events_limit_body_size_and_rate_without_using_the_cookie(tmp_path):
    from web.client_events import MAX_BODY, EventLimiter
    app = create_app(tmp_path / 'data', password='test', testing=True)
    clock = {'now': 0.0}
    app.client_event_limiter = EventLimiter(clock=lambda: clock['now'], limit=2, window=60)
    http = app.test_client()
    other = app.test_client()
    assert http.post('/api/login', json={'password': 'test'}, headers=H).status_code == 200
    assert other.post('/api/login', json={'password': 'test'}, headers=H).status_code == 200
    huge = b'{' + b'x' * (MAX_BODY + 8)
    oversized = http.post(
        '/api/client-events', data=huge, headers={**H, 'Content-Type': 'application/json'})
    assert oversized.status_code == 413
    assert oversized.json['code'] == 'payload_too_large'
    body = {'events': [{'kind': 'page.hidden'}]}
    assert http.post('/api/client-events', json=body, headers=H).status_code == 200
    assert other.post('/api/client-events', json=body, headers=H).status_code == 200
    limited = http.post('/api/client-events', json=body, headers=H)
    assert limited.status_code == 429
    assert limited.json['code'] == 'rate_limited'
    assert len(app.client_event_limiter._hits) == 1
    clock['now'] += 61
    assert http.post('/api/client-events', json=body, headers=H).status_code == 200
    assert len(app.client_event_limiter._hits) == 1


def test_recording_timeline_includes_linked_batch_logs_and_receipt_time(tmp_path):
    recording = uid()
    batch = uid()
    other = uid()
    append(tmp_path, 'events', {
        'time': '2026-10-12T16:28:00+08:00', 'kind': 'live.recording.link_batch',
        'recording_id': recording, 'batch_id': batch,
    }, moment=at(datetime(2026, 10, 12).date()))
    append(tmp_path, 'events', {
        'time': '2026-10-12T16:29:00+08:00', 'kind': 'batch.recognize.end',
        'batch_id': batch, 'candidates': 2,
    }, moment=at(datetime(2026, 10, 12).date()))
    append(tmp_path, 'events', {
        'time': '2026-10-12T16:30:00+08:00', 'kind': 'batch.commit',
        'batch_id': batch, 'saved': 1,
    }, moment=at(datetime(2026, 10, 12).date()))
    append(tmp_path, 'events', {
        'time': '2026-10-12T16:31:00+08:00', 'kind': 'batch.commit',
        'batch_id': other, 'saved': 1,
    }, moment=at(datetime(2026, 10, 12).date()))
    append(tmp_path, 'client', {
        'time': '2026-10-12T16:20:00+08:00', 'received_at': '2026-10-12T16:32:00+08:00',
        'kind': 'live.capture', 'recording_id': recording, 'name': '笔',
    }, moment=at(datetime(2026, 10, 12).date()))
    text = render_timeline(tmp_path, recording_id=recording)
    assert '关联批次' in text and '批次识别结束' in text and '保存入库' in text
    assert other not in text
    assert text.index('批次识别结束') < text.index('保存入库') < text.index('抓拍')
    received = datetime.fromisoformat('2026-10-12T16:32:00+08:00').astimezone()
    assert f"收到{received.strftime('%H:%M:%S')}" in text
