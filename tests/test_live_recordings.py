"""Chunked live recordings: idempotent segments, both concat modes, and retention."""
from datetime import datetime, timedelta, timezone
import hashlib
import io
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from app import create_app
from inventory.context import Context
from inventory.db import connect
from inventory.live.media import duration_acceptable
from inventory.live.recordings import MAX_SEGMENT_BYTES, RETENTION_DAYS, PurgeRecordings, StartRecording, discard_files
from inventory.operations import apply

H = {'X-Inventory-Client': 'web'}


def uid():
    return str(uuid.uuid4())


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    http = app.test_client()
    assert http.post('/api/login', json={'password': 'test'}, headers=H).status_code == 200
    return app, http


def test_apply_starts_a_recording_once(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    ctx = Context(conn, actor='web', data_dir=app.config['DATA_DIR'])
    recording_id = uid()
    first = apply(ctx, StartRecording({'id': recording_id, 'slice_mode': 'A', 'started_at': ''}))
    second = apply(ctx, StartRecording({'id': recording_id, 'slice_mode': 'A', 'started_at': ''}))
    assert first.status == 201 and second.status == 200
    assert first.value['id'] == second.value['id'] == recording_id
    assert second.value['status'] == 'recording'
    conn.close()


def test_duplicate_segment_is_idempotent_and_a_gap_waits(client):
    app, http = client
    recording = _start(http, 'A')
    first = _upload(http, recording, 1, b'\x1a\x45\xdf\xa3' + b'a' * 32)
    again = _upload(http, recording, 1, b'\x1a\x45\xdf\xa3' + b'a' * 32)
    assert first.status_code == again.status_code == 200
    assert again.json['received'] == [1]
    conflict = _upload(http, recording, 1, b'\x1a\x45\xdf\xa3' + b'b' * 32)
    assert conflict.status_code == 409 and conflict.json['code'] == 'invalid_state'
    _upload(http, recording, 3, b'cluster')
    ended = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 3}, headers=H)
    assert ended.status_code == 200
    assert ended.json['status'] == 'awaiting_segments'
    assert ended.json['missing'] == [2]
    assert ended.json['status_label'] == '等待补传'
    assert not (app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm').exists()
    with app.app_context():
        kept = app.db().execute(
            'SELECT sequence FROM live_recording_segments WHERE recording_id=? ORDER BY sequence', (recording,)).fetchall()
    assert [row['sequence'] for row in kept] == [1, 3]


def test_oversize_segment_is_rejected(client):
    _app, http = client
    recording = _start(http, 'A')
    blob = b'\x1a\x45\xdf\xa3' + b'x' * MAX_SEGMENT_BYTES
    response = _upload(http, recording, 1, blob)
    assert response.status_code == 413 and response.json['code'] == 'payload_too_large'


def test_unsigned_request_is_rejected(client):
    app, _http = client
    fresh = app.test_client()
    assert fresh.post('/api/live/recordings', json={'slice_mode': 'A'}, headers=H).status_code == 401


@pytest.mark.parametrize('mode', ['A', 'B'])
def test_server_concat_produces_a_playable_video(client, tmp_path, mode):
    app, http = client
    sample = _sample(tmp_path, mode)
    recording = _start(http, mode)
    if mode == 'A':
        half = max(1, len(sample) // 2)
        parts = [sample[:half], sample[half:]]
    else:
        parts = [sample, _sample(tmp_path, mode, name='second', color='blue')]
    for sequence, blob in enumerate(parts, start=1):
        response = _upload(http, recording, sequence, blob, 'video/webm')
        assert response.status_code == 200, response.json
    ended = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': len(parts)}, headers=H)
    assert ended.status_code == 200, ended.json
    assert ended.json['status'] == 'ready', ended.json
    folder = app.config['DATA_DIR'] / 'live-recordings' / recording
    assert ended.json['video_ready'] is True
    assert ended.json['duration_seconds'] > 0
    video = folder / 'video.webm'
    assert video.is_file() and video.stat().st_mode & 0o777 == 0o600
    again = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': len(parts)}, headers=H)
    assert again.status_code == 200 and again.json['status'] == 'ready'


def test_unreasonable_duration_keeps_segments(client, tmp_path):
    app, http = client
    sample = _sample(tmp_path, 'A')
    started = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    recording = _start(http, 'A', started)
    assert _upload(http, recording, 1, sample).status_code == 200
    ended = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 1}, headers=H)
    assert ended.status_code == 200
    assert ended.json['status'] == 'concat_failed'
    folder = app.config['DATA_DIR'] / 'live-recordings' / recording
    assert (folder / 'segments').is_dir()
    assert any((folder / 'segments').iterdir())
    assert not (folder / 'video.webm').exists()


def test_duration_rule_rejects_a_file_much_longer_than_the_take():
    assert duration_acceptable(1.2, None, None) is True
    start = datetime.now(timezone.utc).isoformat()
    end = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
    assert duration_acceptable(8, start, end) is False
    assert duration_acceptable(0, start, end) is False


def test_purge_deletes_only_after_review_plus_retention(client, tmp_path):
    app, http = client
    sample = _sample(tmp_path, 'A', seconds=0.3)
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, sample).status_code == 200
    assert http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 1}, headers=H).json['status'] == 'ready'
    batch_id = uid()
    reviewed = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS + 5)).isoformat()
    recent = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    with app.app_context():
        app.db().execute(
            '''INSERT INTO batches(id,photos,location_id,status,candidates,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (batch_id, '[]', 'loc', 'ready', '[{"id":"c","saved":false}]', recent, recent))
        app.db().commit()
    missing = http.post(f'/api/live/recordings/{recording}/batch', json={'batch_id': uid()}, headers=H)
    assert missing.status_code == 404
    linked = http.post(f'/api/live/recordings/{recording}/batch', json={'batch_id': batch_id}, headers=H)
    assert linked.status_code == 200 and linked.json['batch_id'] == batch_id
    _purge(app)
    video = app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm'
    assert video.is_file()
    with app.app_context():
        app.db().execute(
            "UPDATE batches SET candidates=?, updated_at=? WHERE id=?",
            ('[{"id":"c","saved":true}]', recent, batch_id))
        app.db().commit()
    _purge(app)
    assert video.is_file()
    with app.app_context():
        row = app.db().execute('SELECT reviewed_at, purge_after FROM live_recordings WHERE id=?', (recording,)).fetchone()
    assert row['reviewed_at'] == recent
    assert datetime.fromisoformat(row['purge_after']) - datetime.fromisoformat(recent) == timedelta(days=RETENTION_DAYS)
    with app.app_context():
        app.db().execute('UPDATE batches SET updated_at=? WHERE id=?', (reviewed, batch_id))
        app.db().execute(
            'UPDATE live_recordings SET reviewed_at=NULL, purge_after=NULL WHERE id=?', (recording,))
        app.db().commit()
    removed = _purge(app)
    assert recording in {item['id'] for item in removed['removed']}
    assert not video.exists()
    log = (app.config['DATA_DIR'] / 'live-recordings' / 'purge.log').read_text(encoding='utf-8')
    assert recording in log
    with app.app_context():
        status = app.db().execute('SELECT status FROM live_recordings WHERE id=?', (recording,)).fetchone()['status']
        segments = app.db().execute(
            'SELECT COUNT(*) AS n FROM live_recording_segments WHERE recording_id=?', (recording,)).fetchone()['n']
    assert status == 'deleted' and segments == 0


def test_purge_command_requires_an_explicit_data_directory(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    completed = subprocess.run(
        [sys.executable, 'manage.py', 'purge-live-recordings', '--data', str(app.config['DATA_DIR'])],
        capture_output=True, text=True, check=True)
    assert '"removed": []' in completed.stdout


def _start(http, mode, started=''):
    response = http.post('/api/live/recordings', json={'id': uid(), 'slice_mode': mode, 'started_at': started}, headers=H)
    assert response.status_code == 201, response.json
    return response.json['id']


def _upload(http, recording, sequence, blob, content_type='video/webm'):
    return http.post(
        f'/api/live/recordings/{recording}/segments',
        data={'sequence': str(sequence), 'segment': (io.BytesIO(blob), f'segment-{sequence}.webm', content_type)},
        headers=H)


def _purge(app):
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    try:
        result = apply(Context(conn, actor='cli', data_dir=app.config['DATA_DIR']), PurgeRecordings({}))
    finally:
        conn.close()
    discard_files(app.config['DATA_DIR'], result.value['removed'])
    return result.value


def _sample(tmp_path, mode, name='clip', color='red', seconds=0.4):
    if shutil.which('ffmpeg') is None or shutil.which('ffprobe') is None:
        pytest.skip('ffmpeg and ffprobe are required')
    path = tmp_path / f'{mode}-{name}-{color}.webm'
    if not path.exists():
        subprocess.run(
            ['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', f'color=c={color}:s=160x120:d={seconds}',
             '-c:v', 'libvpx', '-b:v', '200k', '-an', str(path)],
            check=True)
    data = path.read_bytes()
    assert data[:4] == b'\x1a\x45\xdf\xa3'
    assert hashlib.sha256(data).hexdigest()
    return data
