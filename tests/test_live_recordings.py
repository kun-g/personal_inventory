"""Chunked live recordings: idempotent segments, both concat modes, and retention."""
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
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
from inventory.live.recordings import (
    MAX_SEGMENT_BYTES, RETENTION_DAYS, ConfirmPurge, PurgeRecordings, StartRecording, discard_files,
)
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
        blocked = app.db().execute('SELECT reviewed_at FROM live_recordings WHERE id=?', (recording,)).fetchone()
    assert blocked['reviewed_at'] is None
    with app.app_context():
        app.db().execute(
            '''UPDATE live_backfill_jobs SET status='ready', progress=4, result=?, updated_at=? WHERE id=?''',
            ('{"batch_ids":[]}', recent, recording))
        app.db().commit()
    _purge(app)
    assert video.is_file()
    with app.app_context():
        row = app.db().execute('SELECT reviewed_at, purge_after FROM live_recordings WHERE id=?', (recording,)).fetchone()
    assert row['reviewed_at'] == recent
    assert datetime.fromisoformat(row['purge_after']) - datetime.fromisoformat(recent) == timedelta(days=RETENTION_DAYS)
    with app.app_context():
        app.db().execute('UPDATE batches SET updated_at=? WHERE id=?', (reviewed, batch_id))
        app.db().execute('UPDATE live_backfill_jobs SET updated_at=? WHERE id=?', (reviewed, recording))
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


def test_mode_a_continuation_that_starts_a_new_file_is_rejected(client, tmp_path):
    app, http = client
    recording = _start(http, 'A')
    sample = _sample(tmp_path, 'A', name='header', color='red')
    assert _upload(http, recording, 1, sample).status_code == 200
    rejected = _upload(http, recording, 2, sample)
    assert rejected.status_code == 400, rejected.json
    assert '文件头' in rejected.json['error']
    ftyp = _upload(http, recording, 2, b'\x00\x00\x00\x18ftypisom' + b'\x00' * 8)
    assert ftyp.status_code == 400, ftyp.json
    assert '文件头' in ftyp.json['error']
    folder = app.config['DATA_DIR'] / 'live-recordings' / recording
    assert not (folder / 'video.webm').exists()
    assert list((folder / 'segments').iterdir()) == [folder / 'segments' / '000001.webm']


def test_magic_bytes_inside_a_segment_still_concatenate(client, tmp_path):
    app, http = client
    sample = _sample(tmp_path, 'A', name='magic', color='green')
    half = max(32, len(sample) // 2)
    head, tail = sample[:half], sample[half:]
    assert head[:4] == b'\x1a\x45\xdf\xa3'
    assert tail[:4] != b'\x1a\x45\xdf\xa3'
    assert tail[:8] != b'\x00\x00\x00\x18ftyp'[:8]
    tail = tail + b'\x1a\x45\xdf\xa3' + b'\x00\x00\x00\x18ftyp'
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, head).status_code == 200
    assert _upload(http, recording, 2, tail).status_code == 200
    ended = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 2}, headers=H)
    assert ended.status_code == 200, ended.json
    assert ended.json['status'] == 'ready', ended.json
    video = app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm'
    assert video.is_file() and video.stat().st_size > 0
    assert b'\x1a\x45\xdf\xa3' in video.read_bytes()[4:]


def test_concurrent_end_keeps_one_playable_file(client, tmp_path):
    import threading
    app, http = client
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, _sample(tmp_path, 'A', seconds=0.3)).status_code == 200
    results = []

    def once():
        local = app.test_client()
        assert local.post('/api/login', json={'password': 'test'}, headers=H).status_code == 200
        response = local.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 1}, headers=H)
        results.append((response.status_code, response.get_json()))

    threads = [threading.Thread(target=once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 2
    assert all(code == 200 and body['status'] == 'ready' for code, body in results), results
    video = app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm'
    assert video.is_file() and video.stat().st_size > 0


def test_concat_timeout_is_a_failed_assembly_without_leftover_files(client, tmp_path, monkeypatch):
    app, http = client
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, _sample(tmp_path, 'A', seconds=0.3)).status_code == 200

    folder = app.config['DATA_DIR'] / 'live-recordings' / recording
    kept_partial = folder / 'video.webm.partial.other'
    kept_list = folder / 'concat-other.txt'
    kept_partial.write_bytes(b'other')
    kept_list.write_bytes(b'list')

    def expire(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0] if args else 'ffprobe', timeout=1)

    monkeypatch.setattr('inventory.live.media.subprocess.run', expire)
    ended = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 1}, headers=H)
    assert ended.status_code == 200, ended.json
    assert ended.json['status'] == 'concat_failed'
    assert '超时' in ended.json['error']
    folder = app.config['DATA_DIR'] / 'live-recordings' / recording
    assert not (folder / 'video.webm').exists()
    assert kept_partial.read_bytes() == b'other'
    assert kept_list.read_bytes() == b'list'
    assert list(folder.glob('video.webm.partial.*')) == [kept_partial]
    assert any((folder / 'segments').iterdir())
    again = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 1}, headers=H)
    assert again.status_code == 200 and again.json['status'] == 'concat_failed'
    assert not (folder / 'video.webm').exists()


def test_oversized_segment_ends_incomplete_without_a_hole(client):
    app, http = client
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, b'\x1a\x45\xdf\xa3' + b'a' * 32).status_code == 200
    ended = http.post(
        f'/api/live/recordings/{recording}/end',
        json={'segment_count': 2, 'incomplete': True}, headers=H)
    assert ended.status_code == 200, ended.json
    assert ended.json['status'] == 'concat_failed'
    assert ended.json['video_ready'] is False
    assert '10 MB' in ended.json['error']
    assert not (app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm').exists()
    with app.app_context():
        kept = app.db().execute(
            'SELECT sequence FROM live_recording_segments WHERE recording_id=?', (recording,)).fetchall()
    assert [row['sequence'] for row in kept] == [1]


def test_interrupted_purge_logs_first_and_a_second_run_finishes(client, tmp_path, monkeypatch):
    app, http = client
    recording = _due_recording(app, http, tmp_path)
    folder = app.config['DATA_DIR'] / 'live-recordings' / recording
    extra = folder / 'concat.txt'
    extra.write_bytes(b'list')
    video = folder / 'video.webm'
    planned = _plan(app)
    assert recording in {item['id'] for item in planned['removed']}
    with app.app_context():
        assert app.db().execute('SELECT status FROM live_recordings WHERE id=?', (recording,)).fetchone()['status'] == 'ready'
    real_unlink = Path.unlink
    seen = {'n': 0}

    def interrupt(self, *args, **kwargs):
        seen['n'] += 1
        real_unlink(self, *args, **kwargs)
        if seen['n'] == 1:
            raise OSError('interrupted')

    monkeypatch.setattr(Path, 'unlink', interrupt)
    with pytest.raises(OSError, match='interrupted'):
        discard_files(app.config['DATA_DIR'], planned['removed'])
    log = (app.config['DATA_DIR'] / 'live-recordings' / 'purge.log').read_text(encoding='utf-8')
    assert recording in log and 'video.webm' in log and 'concat.txt' in log
    assert video.exists() ^ extra.exists()
    with app.app_context():
        assert app.db().execute('SELECT status FROM live_recordings WHERE id=?', (recording,)).fetchone()['status'] == 'ready'
    monkeypatch.undo()
    removed = _purge(app)
    assert recording in {item['id'] for item in removed['removed']}
    assert not video.exists() and not extra.exists()
    with app.app_context():
        status = app.db().execute('SELECT status FROM live_recordings WHERE id=?', (recording,)).fetchone()['status']
    assert status == 'deleted'


def test_empty_recording_id_does_not_delete_the_recording_root(tmp_path):
    root = tmp_path / 'data' / 'live-recordings'
    root.mkdir(parents=True)
    (root / 'purge.log').write_text('keep\n', encoding='utf-8')
    kept = root / uid()
    kept.mkdir()
    (kept / 'video.webm').write_bytes(b'abc')
    assert discard_files(tmp_path / 'data', [{'id': '', 'batch_id': '', 'paths': ['video.webm']}]) == 0
    assert (root / 'purge.log').read_text(encoding='utf-8') == 'keep\n'
    assert (kept / 'video.webm').read_bytes() == b'abc'


def test_ready_recording_is_not_reopened_by_a_larger_segment_count(client, tmp_path):
    app, http = client
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, _sample(tmp_path, 'A', seconds=0.3, name='kept')).status_code == 200
    ended = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 1}, headers=H)
    assert ended.status_code == 200 and ended.json['status'] == 'ready'
    again = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 4}, headers=H)
    assert again.status_code == 200, again.json
    assert again.json['status'] == 'ready'
    assert again.json['segment_count'] == 1
    assert again.json['video_ready'] is True
    assert (app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm').is_file()


def test_stale_recording_is_abandoned_and_a_later_purge_removes_it(client):
    app, http = client
    stale = _start(http, 'A')
    fresh = _start(http, 'A')
    assert _upload(http, stale, 1, b'\x1a\x45\xdf\xa3' + b'a' * 16).status_code == 200
    assert _upload(http, fresh, 1, b'\x1a\x45\xdf\xa3' + b'b' * 16).status_code == 200
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    with app.app_context():
        app.db().execute(
            'UPDATE live_recordings SET created_at=?, updated_at=? WHERE id=?', (old, old, stale))
        app.db().execute(
            'UPDATE live_recording_segments SET received_at=? WHERE recording_id=?', (old, stale))
        app.db().commit()
    planned = _plan(app)
    assert stale not in {item['id'] for item in planned['removed']}
    with app.app_context():
        row = app.db().execute(
            'SELECT status, error, purge_after FROM live_recordings WHERE id=?', (stale,)).fetchone()
        fresh_status = app.db().execute(
            'SELECT status FROM live_recordings WHERE id=?', (fresh,)).fetchone()['status']
    assert row['status'] == 'abandoned'
    assert row['error'] == '超过 24 小时没有新片段'
    assert fresh_status == 'recording'
    segment = app.config['DATA_DIR'] / 'live-recordings' / stale / 'segments' / '000001.webm'
    assert segment.is_file()
    due = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    with app.app_context():
        app.db().execute('UPDATE live_recordings SET purge_after=? WHERE id=?', (due, stale))
        app.db().commit()
    removed = _purge(app)
    assert stale in {item['id'] for item in removed['removed']}
    assert not segment.exists()
    log = (app.config['DATA_DIR'] / 'live-recordings' / 'purge.log').read_text(encoding='utf-8')
    assert stale in log and '000001.webm' in log
    with app.app_context():
        status = app.db().execute('SELECT status FROM live_recordings WHERE id=?', (stale,)).fetchone()['status']
    assert status == 'deleted'


def _insert_batch(app, photos):
    batch_id = uid()
    stamp = datetime.now(timezone.utc).isoformat()
    with app.app_context():
        app.db().execute(
            '''INSERT INTO batches(id,photos,location_id,status,candidates,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (batch_id, json.dumps(photos), 'loc', 'queued', '[]', stamp, stamp))
        app.db().commit()
    return batch_id


def test_link_before_ready_keeps_every_batch_and_queues_backfill_later(client, tmp_path):
    app, http = client
    recording = _start(http, 'A')
    first_photo, second_photo = uid(), uid()
    first_batch = _insert_batch(app, [first_photo])
    linked = http.post(f'/api/live/recordings/{recording}/batch', json={
        'batch_id': first_batch,
        'captures': [{'photo_id': first_photo, 'offset_seconds': 1.25, 'item_index': 1, 'label': '磁吸无线充移动电源'}],
    }, headers=H)
    assert linked.status_code == 200, linked.json
    assert linked.json['status'] == 'recording'
    assert linked.json['batch_id'] == first_batch
    assert linked.json['batch_ids'] == [first_batch]
    assert linked.json['backfill']['status'] == ''
    second_batch = _insert_batch(app, [second_photo])
    again = http.post(f'/api/live/recordings/{recording}/batch', json={
        'batch_id': second_batch,
        'captures': [{'photo_id': second_photo, 'offset_seconds': 8.5, 'item_index': 2, 'label': 'Ola Friend'}],
    }, headers=H)
    assert again.status_code == 200, again.json
    assert again.json['batch_id'] == first_batch
    assert again.json['batch_ids'] == [first_batch, second_batch]
    with app.app_context():
        labels = [row['label'] for row in app.db().execute(
            'SELECT label FROM live_captures WHERE recording_id=? ORDER BY offset_seconds', (recording,))]
    assert labels == ['磁吸无线充移动电源', 'Ola Friend']
    sample = _sample(tmp_path, 'A', seconds=0.3)
    assert _upload(http, recording, 1, sample).status_code == 200
    ended = http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 1}, headers=H)
    assert ended.status_code == 200, ended.json
    assert ended.json['status'] == 'ready'
    assert ended.json['backfill']['status'] == 'queued'
    with app.app_context():
        labels = [row['label'] for row in app.db().execute(
            'SELECT label FROM live_captures WHERE recording_id=? ORDER BY offset_seconds', (recording,))]
    assert labels == ['磁吸无线充移动电源', 'Ola Friend']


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
    result = _plan(app)
    discard_files(app.config['DATA_DIR'], result['removed'])
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    try:
        apply(Context(conn, actor='cli', data_dir=app.config['DATA_DIR']),
              ConfirmPurge({'ids': [item['id'] for item in result['removed']]}))
    finally:
        conn.close()
    return result


def _plan(app):
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    try:
        result = apply(Context(conn, actor='cli', data_dir=app.config['DATA_DIR']), PurgeRecordings({}))
    finally:
        conn.close()
    return result.value


def _due_recording(app, http, tmp_path):
    sample = _sample(tmp_path, 'A', seconds=0.3)
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, sample).status_code == 200
    assert http.post(f'/api/live/recordings/{recording}/end', json={'segment_count': 1}, headers=H).json['status'] == 'ready'
    batch_id = uid()
    reviewed = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS + 5)).isoformat()
    with app.app_context():
        app.db().execute(
            '''INSERT INTO batches(id,photos,location_id,status,candidates,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (batch_id, '[]', 'loc', 'ready', '[{"id":"c","saved":true}]', reviewed, reviewed))
        app.db().commit()
    assert http.post(f'/api/live/recordings/{recording}/batch', json={'batch_id': batch_id}, headers=H).status_code == 200
    with app.app_context():
        app.db().execute(
            '''UPDATE live_backfill_jobs SET status='ready', progress=4, result=?, updated_at=? WHERE id=?''',
            ('{"batch_ids":[]}', reviewed, recording))
        app.db().commit()
    return recording


def _open_batch(app, photo):
    batch_id = uid()
    stamp = datetime.now(timezone.utc).isoformat()
    with app.app_context():
        app.db().execute(
            '''INSERT INTO batches(id,photos,location_id,status,candidates,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (batch_id, json.dumps([photo]), 'loc', 'ready', '[{"id":"open","saved":false}]', stamp, stamp))
        app.db().commit()
    return batch_id


def test_late_unreviewed_batch_clears_a_started_retention_clock(client, tmp_path):
    app, http = client
    recording = _due_recording(app, http, tmp_path)
    video = app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm'
    started = _plan(app)
    assert recording in {item['id'] for item in started['removed']}
    assert video.is_file()
    photo = uid()
    batch_id = _open_batch(app, photo)
    linked = http.post(f'/api/live/recordings/{recording}/batch', json={
        'batch_id': batch_id,
        'captures': [{'photo_id': photo, 'offset_seconds': 3, 'item_index': 1, 'label': '后补'}],
    }, headers=H)
    assert linked.status_code == 200, linked.json
    removed = _purge(app)
    assert recording not in {item['id'] for item in removed['removed']}
    assert video.is_file()
    with app.app_context():
        row = app.db().execute(
            'SELECT status, reviewed_at, purge_after FROM live_recordings WHERE id=?', (recording,)).fetchone()
    assert row['status'] == 'ready'
    assert row['reviewed_at'] is None and row['purge_after'] is None


def test_missing_recording_is_rejected_before_a_segment_file_is_written(client):
    import live_capture
    app, http = client
    missing = uid()
    response = _upload(http, missing, 1, b'\x1a\x45\xdf\xa3' + b'a' * 16)
    assert response.status_code == 404
    assert response.json['error'] == '录像不存在'
    assert not (app.config['DATA_DIR'] / 'live-recordings' / missing).exists()
    assert missing not in live_capture._SEGMENT_LOCKS
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, b'\x1a\x45\xdf\xa3' + b'b' * 16).status_code == 200
    assert recording not in live_capture._SEGMENT_LOCKS


def test_resumed_abandoned_recording_clears_its_deadline(client):
    app, http = client
    recording = _start(http, 'A')
    assert _upload(http, recording, 1, b'\x1a\x45\xdf\xa3' + b'a' * 16).status_code == 200
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    with app.app_context():
        app.db().execute(
            'UPDATE live_recordings SET created_at=?, updated_at=? WHERE id=?', (old, old, recording))
        app.db().execute(
            'UPDATE live_recording_segments SET received_at=? WHERE recording_id=?', (old, recording))
        app.db().commit()
    assert recording not in {item['id'] for item in _plan(app)['removed']}
    with app.app_context():
        abandoned = app.db().execute(
            'SELECT status, purge_after FROM live_recordings WHERE id=?', (recording,)).fetchone()
    assert abandoned['status'] == 'abandoned' and abandoned['purge_after']
    old_deadline = abandoned['purge_after']
    assert _upload(http, recording, 2, b'bbbb' + b'c' * 16).status_code == 200
    with app.app_context():
        resumed = app.db().execute(
            'SELECT status, reviewed_at, purge_after FROM live_recordings WHERE id=?', (recording,)).fetchone()
    assert resumed['status'] == 'recording'
    assert resumed['reviewed_at'] is None and resumed['purge_after'] is None
    reviewed = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    batch_id = uid()
    with app.app_context():
        app.db().execute(
            '''INSERT INTO batches(id,photos,location_id,status,candidates,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (batch_id, '[]', 'loc', 'ready', '[{"id":"c","saved":true}]', reviewed, reviewed))
        app.db().execute(
            '''UPDATE live_recordings
               SET status='ready', video_relpath=?, batch_id=?, ended_at=?
               WHERE id=?''',
            (f'{recording}/video.webm', batch_id, reviewed, recording))
        app.db().commit()
    row, removed = None, None
    with app.app_context():
        from inventory.context import Context
        from inventory.live.recordings import PurgeRecordings
        from inventory.operations import apply
        conn = app.db()
        result = apply(Context(conn, actor='cli', data_dir=app.config['DATA_DIR']), PurgeRecordings({}))
        row = conn.execute(
            'SELECT reviewed_at, purge_after FROM live_recordings WHERE id=?', (recording,)).fetchone()
        removed = result.value['removed']
    assert recording not in {item['id'] for item in removed}
    assert row['reviewed_at'] == reviewed
    assert row['purge_after'] != old_deadline
    assert datetime.fromisoformat(row['purge_after']) - datetime.fromisoformat(reviewed) == timedelta(days=RETENTION_DAYS)


def test_purge_retry_after_deleted_files_clears_the_video_pointer(client, tmp_path):
    app, http = client
    recording = _due_recording(app, http, tmp_path)
    video = app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm'
    planned = _plan(app)
    assert recording in {item['id'] for item in planned['removed']}
    discard_files(app.config['DATA_DIR'], planned['removed'])
    assert not video.exists()
    with app.app_context():
        pending = app.db().execute(
            'SELECT status, video_relpath FROM live_recordings WHERE id=?', (recording,)).fetchone()
    assert pending['status'] == 'ready' and pending['video_relpath']
    removed = _purge(app)
    assert recording in {item['id'] for item in removed['removed']}
    with app.app_context():
        done = app.db().execute(
            'SELECT status, video_relpath FROM live_recordings WHERE id=?', (recording,)).fetchone()
    assert done['status'] == 'deleted' and done['video_relpath'] is None


def test_abandoned_recording_keeps_its_clock_after_a_late_open_batch(client, tmp_path):
    app, http = client
    recording = _due_recording(app, http, tmp_path)
    video = app.config['DATA_DIR'] / 'live-recordings' / recording / 'video.webm'
    with app.app_context():
        app.db().execute("UPDATE live_recordings SET status='abandoned' WHERE id=?", (recording,))
        app.db().commit()
    started = _plan(app)
    assert recording in {item['id'] for item in started['removed']}
    with app.app_context():
        clock = app.db().execute(
            'SELECT purge_after FROM live_recordings WHERE id=?', (recording,)).fetchone()['purge_after']
    assert clock
    photo = uid()
    batch_id = _open_batch(app, photo)
    linked = http.post(f'/api/live/recordings/{recording}/batch', json={
        'batch_id': batch_id,
        'captures': [{'photo_id': photo, 'offset_seconds': 4, 'item_index': 1, 'label': '未核对'}],
    }, headers=H)
    assert linked.status_code == 200, linked.json
    removed = _purge(app)
    assert recording in {item['id'] for item in removed['removed']}
    assert not video.exists()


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
