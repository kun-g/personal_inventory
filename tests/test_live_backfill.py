"""Recording backfill proposes missed items without touching the live batch."""
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from app import create_app
from inventory.context import Context
from inventory.db import connect
from inventory.errors import DomainError
from inventory.live.align import coverage
from inventory.live import intake
from inventory.live.intake import (
    classify_items, frame_stats, saved_segments, transcribe, whisper_command,
)
from inventory.live.recordings import PurgeRecordings
from inventory.models.errors import ModelError
from inventory.operations import apply
from locations import CARRY, UNLOCATED

H = {'X-Inventory-Client': 'web'}


def uid():
    return str(uuid.uuid4())


def jpeg(color):
    image = io.BytesIO()
    Image.new('RGB', (8, 8), color).save(image, 'JPEG')
    return image.getvalue()


def test_uncertain_overlap_is_kept_and_a_clear_match_is_not():
    covered = coverage({'start': 0, 'end': 2}, '红色杯子', [
        {'offset_seconds': 2, 'item_index': 1, 'label': '红色杯子'}])
    assert covered['covered'] is True
    uncertain = coverage({'start': 4, 'end': 6}, '蓝色胶带', [
        {'offset_seconds': 4, 'item_index': 2, 'label': ''}])
    assert uncertain == {'covered': False, 'note': '可能和实时抓拍第 2 件重复'}
    separate = coverage({'start': 19, 'end': 21}, '绿色盆栽', [
        {'offset_seconds': 20, 'item_index': 3, 'label': '黑色键盘'}])
    assert separate == {'covered': False, 'note': ''}
    outside = coverage({'start': 0, 'end': 2}, '红色杯子', [
        {'offset_seconds': 2.01, 'item_index': 1, 'label': '红色杯子'}])
    assert outside == {'covered': False, 'note': ''}
    contained = coverage({'start': 0, 'end': 2}, '键盘膜', [
        {'offset_seconds': 1, 'item_index': 4, 'label': '键盘'}])
    assert contained == {'covered': False, 'note': '可能和实时抓拍第 4 件重复'}


def _client(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    http = app.test_client()
    assert http.post('/api/login', json={'password': 'test'}, headers=H).status_code == 200
    return app, http


def _upload(http, color, name):
    uploaded = http.post('/api/photos', data={'photo': (io.BytesIO(jpeg(color)), name)}, headers=H)
    assert uploaded.status_code == 200
    return uploaded.json['id']


def _ready(app, http):
    photos = [_upload(http, color, f'{color}.jpg') for color in ('red', 'blue', 'black')]
    created = http.post('/api/batches', json={
        'id': uid(), 'photos': photos, 'location_id': UNLOCATED,
    }, headers=H)
    assert created.status_code == 201
    manual = http.post(f"/api/batches/{created.json['id']}/manual", headers=H)
    assert manual.status_code == 200 and manual.json['photos'] == photos
    recording = uid()
    stamp = '2026-10-12T00:00:00+00:00'
    with app.app_context():
        app.db().execute(
            '''INSERT INTO live_recordings(
                   id,status,slice_mode,started_at,video_relpath,error,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?)''',
            (recording, 'ready', 'A', stamp, f'{recording}/video.webm', '', stamp, stamp))
        app.db().commit()
    return photos, manual.json, recording


def _analyzed():
    frames = {name: jpeg(color) for name, color in (
        ('蓝色胶带', 'green'), ('白色充电器', 'white'), ('绿色盆栽', 'yellow'), ('红色杯子', 'purple'))}
    segments = [
        {'id': 's1', 'start': 0, 'end': 2, 'label': '红色杯子', 'location_said': '', 'narration': []},
        {'id': 's2', 'start': 4, 'end': 6, 'label': '蓝色胶带', 'location_said': '', 'narration': []},
        {'id': 's3', 'start': 10, 'end': 12, 'label': '白色充电器', 'location_said': '随身', 'narration': []},
        {'id': 's4', 'start': 19, 'end': 21, 'label': '绿色盆栽', 'location_said': '', 'narration': []},
    ]
    candidates = [
        {'segment': 's1', 'name': '红色杯子', 'frame_bytes': [frames['红色杯子']]},
        {'segment': 's2', 'name': '蓝色胶带', 'frame_bytes': [frames['蓝色胶带']]},
        {'segment': 's3', 'name': '白色充电器', 'frame_bytes': [frames['白色充电器']],
         'narration_facts': {'quantity': '两条'}, 'precision': 'exact', 'quantity': 2, 'unit': '条'},
        {'segment': 's4', 'name': '绿色盆栽', 'frame_bytes': [frames['绿色盆栽']]},
    ]
    return {'segments': segments, 'candidates': candidates}


def _link(http, recording, batch, photos):
    linked = http.post(f'/api/live/recordings/{recording}/batch', json={
        'batch_id': batch['id'],
        'captures': [
            {'photo_id': photos[0], 'offset_seconds': 1, 'item_index': 1, 'label': '红色杯子'},
            {'photo_id': photos[1], 'offset_seconds': 5, 'item_index': 2, 'label': ''},
            {'photo_id': photos[2], 'offset_seconds': 20, 'item_index': 3, 'label': '黑色键盘'},
        ],
    }, headers=H)
    assert linked.status_code == 200
    assert linked.json['backfill']['status'] == 'queued'
    return linked.json


def test_backfill_adds_a_separate_batch_and_can_be_rerun(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    app.config['BACKFILL_ANALYZE'] = lambda _app, _job: _analyzed()
    _link(http, recording, batch, photos)
    again = http.post(f'/api/live/recordings/{recording}/batch', json={'batch_id': batch['id']}, headers=H)
    assert again.status_code == 200
    with app.app_context():
        jobs = app.db().execute('SELECT COUNT(*) AS n FROM live_backfill_jobs').fetchone()['n']
    assert jobs == 1
    assert app.jobs.run_one(lane='model') is False
    assert app.jobs.run_one(lane='backfill') is True
    assert app.jobs.run_one('backfill') is False

    view = http.get(f'/api/live/recordings/{recording}', headers=H).json
    assert view['backfill']['status'] == 'ready'
    assert view['backfill']['found'] == 3
    assert len(view['backfill']['batch_ids']) == 1
    supplement_id = view['backfill']['batch_ids'][0]
    assert supplement_id != batch['id']
    live = http.get(f"/api/batches/{batch['id']}", headers=H).json
    assert live['photos'] == photos
    assert '白色充电器' not in {row['name'] for row in live['candidates']}
    supplement = http.get(f'/api/batches/{supplement_id}', headers=H).json
    by_name = {row['name']: row for row in supplement['candidates']}
    assert set(by_name) == {'蓝色胶带', '白色充电器', '绿色盆栽'}
    assert all(row['identity'] == 'pending' and row['saved'] is False for row in supplement['candidates'])
    assert '可能和实时抓拍第 2 件重复' in by_name['蓝色胶带']['notes']
    assert '可能和实时抓拍' not in by_name['绿色盆栽']['notes']
    assert by_name['白色充电器']['location_id'] == CARRY
    assert by_name['白色充电器']['quantity'] == 2
    assert by_name['白色充电器']['precision'] == 'exact'
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) AS n FROM items').fetchone()['n'] == 0
    job = http.get(f'/api/jobs/backfill/{recording}', headers=H).json
    assert job['status'] == 'ready'
    assert job['progress'] == {'completed': 4, 'total': 4}
    assert job['result_ref'] == f'/api/live/recordings/{recording}'

    first_ids = [row['id'] for row in supplement['candidates']]
    with app.app_context():
        app.db().execute(
            "UPDATE live_backfill_jobs SET status='queued', attempts=0, error=NULL WHERE id=?", (recording,))
        app.db().commit()
    assert app.jobs.run_one('backfill') is True
    with app.app_context():
        extra = app.db().execute('SELECT COUNT(*) AS n FROM batches WHERE id!=?', (batch['id'],)).fetchone()['n']
    assert extra == 1
    again_ids = [row['id'] for row in http.get(f'/api/batches/{supplement_id}', headers=H).json['candidates']]
    assert again_ids == first_ids
    assert http.get(f"/api/batches/{batch['id']}", headers=H).json['photos'] == photos


def test_failed_backfill_retries_without_changing_the_live_batch(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    calls = {'n': 0}

    def analyze(_app, _job):
        calls['n'] += 1
        if calls['n'] == 1:
            raise DomainError('invalid', '整理结果缺少截图')
        return _analyzed()

    app.config['BACKFILL_ANALYZE'] = analyze
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    failed = http.get(f'/api/live/recordings/{recording}', headers=H).json
    assert failed['backfill']['status'] == 'failed'
    assert '截图' in failed['backfill']['error']
    assert http.get(f"/api/batches/{batch['id']}", headers=H).json['photos'] == photos
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) AS n FROM batches').fetchone()['n'] == 1
    retried = http.post(f'/api/live/recordings/{recording}/backfill', json={}, headers=H)
    assert retried.status_code == 202
    assert retried.json['backfill']['status'] == 'queued'
    assert app.jobs.run_one('backfill') is True
    done = http.get(f'/api/live/recordings/{recording}', headers=H).json
    assert done['backfill']['status'] == 'ready' and done['backfill']['found'] == 3
    idle = http.post(f'/api/live/recordings/{recording}/backfill', json={}, headers=H)
    assert idle.status_code == 200 and idle.json['backfill']['status'] == 'ready'
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) AS n FROM batches').fetchone()['n'] == 2
        assert app.db().execute('SELECT COUNT(*) AS n FROM items').fetchone()['n'] == 0


def test_retryable_model_failure_waits_and_then_publishes_once(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    calls = {'n': 0}

    def analyze(_app, _job):
        calls['n'] += 1
        if calls['n'] == 1:
            raise ModelError('network')
        return _analyzed()

    app.config['BACKFILL_ANALYZE'] = analyze
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    with app.app_context():
        row = app.db().execute('SELECT status, retry_at FROM live_backfill_jobs WHERE id=?', (recording,)).fetchone()
    assert row['status'] == 'retrying' and row['retry_at']
    assert app.jobs.run_one('backfill') is False
    app.jobs.clock = lambda: row['retry_at'] + 1
    assert app.jobs.run_one('backfill') is True
    done = http.get(f'/api/live/recordings/{recording}', headers=H).json
    assert done['backfill']['found'] == 3
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) AS n FROM batches WHERE id!=?', (batch['id'],)).fetchone()['n'] == 1


def test_retention_waits_until_backfill_and_its_batches_are_saved(tmp_path):
    app, _http = _client(tmp_path)
    recording, live_id, supplement_id = uid(), uid(), uid()
    stamp = '2026-10-01T00:00:00+00:00'
    saved = '[{"id":"c","saved":true}]'
    waiting = '[{"id":"c","saved":false}]'
    with app.app_context():
        conn = app.db()
        conn.execute(
            '''INSERT INTO batches(id,photos,location_id,status,candidates,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (live_id, '[]', 'loc', 'ready', saved, stamp, stamp))
        conn.execute(
            '''INSERT INTO batches(id,photos,location_id,status,candidates,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (supplement_id, '[]', 'loc', 'ready', waiting, stamp, stamp))
        conn.execute(
            '''INSERT INTO live_recordings(
                   id,batch_id,status,slice_mode,started_at,video_relpath,error,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?)''',
            (recording, live_id, 'ready', 'A', stamp, f'{recording}/video.webm', '', stamp, stamp))
        conn.execute(
            '''INSERT INTO live_backfill_jobs(id,status,progress,found_count,result,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (recording, 'queued', 0, 0, '{}', stamp, stamp))
        conn.commit()

    def reviewed():
        conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
        try:
            apply(Context(conn, actor='cli', data_dir=app.config['DATA_DIR']), PurgeRecordings({}))
            return conn.execute(
                'SELECT reviewed_at FROM live_recordings WHERE id=?', (recording,)).fetchone()['reviewed_at']
        finally:
            conn.close()

    assert reviewed() is None
    with app.app_context():
        app.db().execute(
            '''UPDATE live_backfill_jobs SET status='ready', progress=4, result=? WHERE id=?''',
            (json.dumps({'batch_ids': [supplement_id]}), recording))
        app.db().commit()
    assert reviewed() is None
    with app.app_context():
        app.db().execute('UPDATE batches SET candidates=? WHERE id=?', (saved, supplement_id))
        app.db().commit()
    assert reviewed() == stamp


def _recording(conn, recording, live_id, *, status='ready', video=True, stamp='2026-08-01T00:00:00+00:00'):
    conn.execute(
        '''INSERT INTO live_recordings(
               id,batch_id,status,slice_mode,started_at,video_relpath,error,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?)''',
        (recording, live_id, status, 'A', stamp, f'{recording}/video.webm' if video else '', '', stamp, stamp))


def _batch(conn, batch_id, stamp, *, saved=True):
    candidates = '[{"id":"c","saved":true}]' if saved else '[{"id":"c","saved":false}]'
    conn.execute(
        '''INSERT INTO batches(id,photos,location_id,status,candidates,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?)''',
        (batch_id, '[]', 'loc', 'ready', candidates, stamp, stamp))


def _reviewed_row(app, recording):
    conn = connect(app.config['DATA_DIR'] / 'inventory.sqlite3')
    try:
        result = apply(Context(conn, actor='cli', data_dir=app.config['DATA_DIR']), PurgeRecordings({}))
        row = conn.execute(
            'SELECT reviewed_at, purge_after FROM live_recordings WHERE id=?', (recording,)).fetchone()
        return row, result['removed']
    finally:
        conn.close()


def test_retention_uses_the_later_review_time(tmp_path):
    app, _http = _client(tmp_path)
    recording, live_id, supplement_id = uid(), uid(), uid()
    live_stamp, supplement_stamp = '2026-08-01T00:00:00+00:00', '2026-10-11T00:00:00+00:00'
    with app.app_context():
        conn = app.db()
        _batch(conn, live_id, live_stamp)
        _batch(conn, supplement_id, supplement_stamp)
        _recording(conn, recording, live_id, stamp=live_stamp)
        conn.execute(
            '''INSERT INTO live_backfill_jobs(id,status,progress,found_count,result,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (recording, 'ready', 4, 1, json.dumps({'batch_ids': [supplement_id]}), live_stamp, live_stamp))
        conn.commit()
    row, removed = _reviewed_row(app, recording)
    assert row['reviewed_at'] == supplement_stamp
    assert datetime.fromisoformat(row['purge_after']) - datetime.fromisoformat(supplement_stamp) == timedelta(days=30)
    assert recording not in {item['id'] for item in removed}


def test_failed_or_missing_backfill_still_starts_retention(tmp_path):
    app, _http = _client(tmp_path)
    failed_id, missing_id = uid(), uid()
    live_stamp, failed_stamp = '2026-08-01T00:00:00+00:00', '2026-10-01T00:00:00+00:00'
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    with app.app_context():
        conn = app.db()
        failed_live, missing_live, partial = uid(), uid(), uid()
        _batch(conn, failed_live, live_stamp)
        _batch(conn, partial, live_stamp, saved=False)
        _batch(conn, missing_live, old)
        _recording(conn, failed_id, failed_live, stamp=live_stamp)
        _recording(conn, missing_id, missing_live, stamp=old)
        conn.execute(
            '''INSERT INTO live_backfill_jobs(id,status,progress,found_count,result,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (failed_id, 'failed', 1, 0, json.dumps({'batch_ids': [partial]}), live_stamp, failed_stamp))
        conn.commit()
    failed, _removed = _reviewed_row(app, failed_id)
    assert failed['reviewed_at'] == failed_stamp
    missing, removed = _reviewed_row(app, missing_id)
    assert missing['reviewed_at'] == old
    assert missing_id in {item['id'] for item in removed}
    with app.app_context():
        app.db().execute(
            "UPDATE live_backfill_jobs SET status='retrying', retry_at=? WHERE id=?",
            ('2099-01-01T00:00:00+00:00', failed_id))
        app.db().execute(
            'UPDATE live_recordings SET reviewed_at=NULL, purge_after=NULL WHERE id=?', (failed_id,))
        app.db().commit()
    waiting, _ = _reviewed_row(app, failed_id)
    assert waiting['reviewed_at'] is None


def test_retry_keeps_the_first_segmentation_and_drops_a_stale_classification(tmp_path, monkeypatch):
    segments = [{'id': 'S01', 'start': 0, 'end': 1, 'label': '杯子'}]
    (tmp_path / 'segments.json').write_text(json.dumps(segments), encoding='utf-8')
    (tmp_path / 'segment_response.txt').write_text('{"segments":[]}', encoding='utf-8')
    (tmp_path / 'candidates.json').write_text(
        json.dumps([{'segment': 'S01', 'name': '杯子'}]), encoding='utf-8')
    (tmp_path / 'frames.json').write_text(json.dumps({'frames': []}), encoding='utf-8')
    assert saved_segments(tmp_path) == segments
    assert (tmp_path / 'candidates.json').is_file()

    def fail(*_args, **_kwargs):
        raise AssertionError('model')

    kept = classify_items(tmp_path / 'video.mp4', tmp_path, complete=fail)
    assert kept[0]['name'] == '杯子'

    seen = []

    def classify_one(_video, _out, segment, _system, _existing, _frames, _complete):
        seen.append(segment['id'])
        return {'segment': segment['id'], 'name': '键盘'}

    monkeypatch.setattr(intake, 'classify_segment', classify_one)
    (tmp_path / 'segments.json').write_text(json.dumps([
        *segments, {'id': 'S02', 'start': 1, 'end': 2, 'label': '键盘'},
    ]), encoding='utf-8')
    continued = classify_items(tmp_path / 'video.mp4', tmp_path, complete=fail)
    assert seen == ['S02']
    assert [item['name'] for item in continued] == ['杯子', '键盘']

    (tmp_path / 'segment_response.txt').unlink()
    assert saved_segments(tmp_path) is None
    assert not (tmp_path / 'candidates.json').exists()


def test_whisper_command_is_isolated_and_transcribe_is_not_stubbed(tmp_path, monkeypatch):
    audio = tmp_path / 'clip.wav'
    output = tmp_path / 'clip.whisper.json'
    command = whisper_command(audio, output, model='demo', prompt='测')
    assert command[:5] == ['uv', 'run', '--no-project', '--with', 'mlx-whisper']
    assert command[5] == 'python'
    assert command[6].endswith('whisper_worker.py')
    assert command[7:] == [str(audio), str(output), '--model', 'demo', '--prompt', '测']
    assert all(isinstance(part, str) for part in command)
    probe = subprocess.run(
        [sys.executable, '-c',
         'import inventory.live.intake, sys; '
         'raise SystemExit("mlx_whisper" in sys.modules or "numpy" in sys.modules)'],
        capture_output=True, text=True, timeout=30)
    assert probe.returncode == 0, probe.stderr

    monkeypatch.setattr(intake.shutil, 'which', lambda _name: None)
    with pytest.raises(ModelError) as missing:
        transcribe(audio)
    assert missing.value.retryable is True
    assert missing.value.details['reason'] == 'whisper_missing'
    assert 'uv' in missing.value.to_dict()['error']

    payload = {'language': 'zh', 'model': 'demo', 'segments': []}

    class Finished:
        returncode = 0

        def communicate(self, timeout=None):
            assert timeout == intake.WHISPER_TIMEOUT
            output.write_text(json.dumps(payload), encoding='utf-8')
            return b'', b''

    recorded = {}

    def popen(argv, **kwargs):
        recorded['argv'] = argv
        recorded['kwargs'] = kwargs
        return Finished()

    monkeypatch.setattr(intake.shutil, 'which', lambda _name: '/usr/bin/uv')
    monkeypatch.setattr(intake.subprocess, 'Popen', popen)
    assert transcribe(audio, model='demo') == payload
    assert recorded['argv'] == whisper_command(audio, output, model='demo', prompt=intake.WHISPER_PROMPT)
    assert recorded['kwargs'].get('start_new_session') is True


def test_video_without_audio_skips_transcription_and_still_cuts_from_frames(tmp_path, monkeypatch):
    video = tmp_path / 'silent.mp4'
    video.write_bytes(b'video')
    info = {'streams': [{'codec_type': 'video', 'width': 16, 'height': 16}]}
    monkeypatch.setattr(intake, 'probe', lambda _video: info)
    monkeypatch.setattr(intake, 'extract_audio', lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('audio')))
    monkeypatch.setattr(intake, 'transcribe', lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('speech')))
    monkeypatch.setattr(intake, 'frame_stats', lambda *_args, **_kwargs: [
        {'t': 0, 'sharpness': 1, 'motion': 0, 'scene_score': 0},
        {'t': 0.25, 'sharpness': 2, 'motion': 0, 'scene_score': 0},
    ])
    result = intake.extract_to(video, tmp_path / 'out')
    assert result['transcript'] == {'text': '', 'segments': []}
    saved = json.loads((tmp_path / 'out' / 'transcript.json').read_text(encoding='utf-8'))
    assert saved['segments'] == []
    assert intake.narration_intro([]) == '这段录像没有音轨，没有讲解。请只根据画面切分。'
    spoken = intake.narration_intro([{'start': 1, 'end': 2, 'text': '杯子'}])
    assert '杯子' in spoken
    assert '没有音轨' not in spoken
    filtered = {'text': 'hmm', 'segments': [
        {'start': 0, 'end': 0.4, 'text': 'hmm', 'no_speech_prob': 0.9}]}
    assert intake.clean_transcript(filtered) == []
    quiet = intake.transcript_intro(filtered)
    assert '没有可用讲解' in quiet
    assert '没有音轨' not in quiet
    assert '没有音轨' in intake.transcript_intro({'text': '', 'segments': []})


def test_ffmpeg_and_whisper_failures_name_the_local_step(tmp_path, monkeypatch):
    noise = b'download progress ' + b'x' * 240
    def run(args, **_kwargs):
        raise subprocess.CalledProcessError(1, args, stderr=noise + b' Output file does not contain any stream')

    monkeypatch.setattr(intake.subprocess, 'run', run)
    with pytest.raises(DomainError) as ffmpeg_error:
        intake.extract_audio(Path('clip.mp4'), Path('audio.wav'))
    message = ffmpeg_error.value.to_dict()['error']
    assert '云端' not in message
    assert message.startswith('ffmpeg 失败：')
    assert 'does not contain any stream' in message
    assert 'download progress' not in message
    assert ffmpeg_error.value.details['reason'] == 'ffmpeg'

    audio = tmp_path / 'clip.wav'
    output = tmp_path / 'clip.whisper.json'

    class Failed:
        returncode = 1

        def communicate(self, timeout=None):
            return b'', (b'download progress ' + b'x' * 240 + b' whisper: model files are missing')

    monkeypatch.setattr(intake.shutil, 'which', lambda _name: '/usr/bin/uv')
    monkeypatch.setattr(intake.subprocess, 'Popen', lambda *_args, **_kwargs: Failed())
    with pytest.raises(DomainError) as whisper_error:
        transcribe(audio)
    spoken = whisper_error.value.to_dict()['error']
    assert '云端' not in spoken
    assert spoken.startswith('讲解转写失败：')
    assert 'model files are missing' in spoken
    assert 'download progress' not in spoken
    assert not output.exists()


def test_real_whisper_worker_skips_without_mlx():
    if shutil.which('uv') is None:
        pytest.skip('uv is not installed')
    probe = subprocess.run(
        ['uv', 'run', '--offline', '--with', 'mlx-whisper', 'python', '-c', 'import mlx_whisper'],
        capture_output=True, text=True, timeout=60)
    if probe.returncode != 0:
        pytest.skip('mlx-whisper is not available offline')
    worker = Path(intake.WHISPER_WORKER)
    ran = subprocess.run(
        ['uv', 'run', '--offline', '--with', 'mlx-whisper', 'python', str(worker), '--help'],
        capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0


def test_frame_read_times_out_and_kills_ffmpeg(monkeypatch):
    read_fd, write_fd = os.pipe()

    class Proc:
        def __init__(self):
            self.stdout = os.fdopen(read_fd, 'rb', buffering=0)
            self.killed = False
            self.returncode = None

        def poll(self):
            return self.returncode

        def kill(self):
            self.killed = True
            self.returncode = -9
            os.close(write_fd)

        def wait(self, timeout=None):
            return self.returncode

    proc = Proc()
    monkeypatch.setattr(intake.subprocess, 'Popen', lambda *_args, **_kwargs: proc)
    monkeypatch.setattr(intake, 'FFMPEG_TIMEOUT', 0.2)
    info = {'streams': [{'codec_type': 'video', 'width': 16, 'height': 16}]}
    with pytest.raises(ModelError) as caught:
        frame_stats(Path('clip.mp4'), info)
    assert caught.value.retryable is True
    assert caught.value.details['reason'] == 'local_timeout'
    assert '云端' not in caught.value.to_dict()['error']
    assert proc.killed is True


def _orphan_script(path):
    """Direct child accepts SIGTERM. The grandchild ignores it and must still die."""
    path.write_text(
        'import os, signal, sys, time\n'
        'child = os.fork()\n'
        'if child == 0:\n'
        '    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
        '    with open(sys.argv[1], "w", encoding="utf-8") as handle:\n'
        '        handle.write(str(os.getpid()))\n'
        '    time.sleep(30)\n'
        '    os._exit(0)\n'
        'while True:\n'
        '    time.sleep(30)\n',
        encoding='utf-8')


def test_transcribe_timeout_kills_a_grandchild_that_ignores_sigterm(tmp_path, monkeypatch):
    script = tmp_path / 'orphan.py'
    pidfile = tmp_path / 'grand.pid'
    _orphan_script(script)
    monkeypatch.setattr(intake, 'WHISPER_TIMEOUT', 0.4)
    monkeypatch.setattr(intake, 'STOP_GRACE', 0.2)
    monkeypatch.setattr(intake.shutil, 'which', lambda _name: sys.executable)
    monkeypatch.setattr(intake, 'whisper_command', lambda *_args, **_kwargs: [sys.executable, str(script), str(pidfile)])
    with pytest.raises(ModelError) as caught:
        transcribe(tmp_path / 'clip.wav')
    assert caught.value.details['reason'] == 'local_timeout'
    assert pidfile.is_file()
    _assert_dead(int(pidfile.read_text(encoding='utf-8')))


def _hang_script(path):
    path.write_text(
        'import os, signal, sys, time\n'
        'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
        'child = os.fork()\n'
        'if child == 0:\n'
        '    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
        '    with open(sys.argv[1], "w", encoding="utf-8") as handle:\n'
        '        handle.write(str(os.getpid()))\n'
        '    time.sleep(30)\n'
        '    os._exit(0)\n'
        'if "--byte" in sys.argv:\n'
        '    os.write(1, b"\\x00")\n'
        'time.sleep(30)\n',
        encoding='utf-8')


def _assert_dead(pid):
    deadline = time.time() + 2
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    raise AssertionError('grandchild still alive')


def test_transcribe_timeout_kills_the_grandchild(tmp_path, monkeypatch):
    script = tmp_path / 'hang.py'
    pidfile = tmp_path / 'grand.pid'
    _hang_script(script)
    monkeypatch.setattr(intake, 'WHISPER_TIMEOUT', 0.4)
    monkeypatch.setattr(intake, 'STOP_GRACE', 0.2)
    monkeypatch.setattr(intake.shutil, 'which', lambda _name: sys.executable)
    monkeypatch.setattr(intake, 'whisper_command', lambda *_args, **_kwargs: [sys.executable, str(script), str(pidfile)])
    with pytest.raises(ModelError) as caught:
        transcribe(tmp_path / 'clip.wav')
    assert caught.value.details['reason'] == 'local_timeout'
    assert '云端' not in caught.value.to_dict()['error']
    assert pidfile.is_file()
    _assert_dead(int(pidfile.read_text(encoding='utf-8')))


def test_partial_frame_times_out_and_kills_the_grandchild(tmp_path, monkeypatch):
    script = tmp_path / 'hang.py'
    pidfile = tmp_path / 'grand.pid'
    _hang_script(script)
    recorded = {}
    real_popen = subprocess.Popen

    def popen(_args, **kwargs):
        recorded.update(kwargs)
        return real_popen([sys.executable, str(script), str(pidfile), '--byte'], **kwargs)

    monkeypatch.setattr(intake.subprocess, 'Popen', popen)
    monkeypatch.setattr(intake, 'FFMPEG_TIMEOUT', 0.5)
    monkeypatch.setattr(intake, 'STOP_GRACE', 0.2)
    info = {'streams': [{'codec_type': 'video', 'width': 16, 'height': 16}]}
    with pytest.raises(ModelError) as caught:
        frame_stats(Path('clip.mp4'), info)
    assert recorded.get('start_new_session') is True
    assert recorded.get('bufsize') == 0
    assert caught.value.details['reason'] == 'local_timeout'
    assert pidfile.is_file()
    _assert_dead(int(pidfile.read_text(encoding='utf-8')))


def test_retry_success_recomputes_retention_and_a_waiting_video_does_not(tmp_path):
    app, _http = _client(tmp_path)
    recording, waiting, live_id, supplement_id, waiting_live = uid(), uid(), uid(), uid(), uid()
    live_stamp, failed_stamp = '2026-08-01T00:00:00+00:00', '2026-09-01T00:00:00+00:00'
    later_failure, supplement_stamp = '2026-10-11T12:00:00+00:00', '2026-10-11T00:00:00+00:00'
    with app.app_context():
        conn = app.db()
        _batch(conn, live_id, live_stamp)
        _batch(conn, supplement_id, supplement_stamp, saved=False)
        _batch(conn, waiting_live, live_stamp)
        _recording(conn, recording, live_id, stamp=live_stamp)
        _recording(conn, waiting, waiting_live, status='awaiting_segments', video=False, stamp=live_stamp)
        conn.execute(
            '''UPDATE live_recordings SET reviewed_at=?, purge_after=? WHERE id=?''',
            (live_stamp, '2026-08-31T00:00:00+00:00', waiting))
        conn.execute(
            '''INSERT INTO live_backfill_jobs(id,status,progress,found_count,result,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (recording, 'failed', 1, 0, '{}', live_stamp, failed_stamp))
        conn.commit()

    failed, removed = _reviewed_row(app, recording)
    assert failed['reviewed_at'] == failed_stamp
    assert recording in {item['id'] for item in removed}
    held, held_removed = _reviewed_row(app, waiting)
    assert held['reviewed_at'] == live_stamp
    assert held['purge_after'] == '2026-08-31T00:00:00+00:00'
    assert waiting in {item['id'] for item in held_removed}

    with app.app_context():
        app.db().execute("UPDATE live_backfill_jobs SET status='queued' WHERE id=?", (recording,))
        app.db().commit()
    paused, paused_removed = _reviewed_row(app, recording)
    assert paused['reviewed_at'] == failed_stamp
    assert recording not in {item['id'] for item in paused_removed}

    with app.app_context():
        app.db().execute(
            "UPDATE live_backfill_jobs SET status='failed', updated_at=? WHERE id=?",
            (later_failure, recording))
        app.db().commit()
    again, again_removed = _reviewed_row(app, recording)
    assert again['reviewed_at'] == failed_stamp
    assert recording in {item['id'] for item in again_removed}

    with app.app_context():
        app.db().execute(
            '''UPDATE live_backfill_jobs SET status='ready', result=? WHERE id=?''',
            (json.dumps({'batch_ids': [supplement_id]}), recording))
        app.db().commit()
    opened, opened_removed = _reviewed_row(app, recording)
    assert opened['reviewed_at'] is None
    assert recording not in {item['id'] for item in opened_removed}

    with app.app_context():
        app.db().execute(
            'UPDATE batches SET candidates=? WHERE id=?',
            ('[{"id":"c","saved":true}]', supplement_id))
        app.db().commit()
    saved, saved_removed = _reviewed_row(app, recording)
    assert saved['reviewed_at'] == supplement_stamp
    assert datetime.fromisoformat(saved['purge_after']) - datetime.fromisoformat(supplement_stamp) == timedelta(days=30)
    assert recording not in {item['id'] for item in saved_removed}


def test_stale_awaiting_upload_keeps_an_existing_deadline(tmp_path):
    app, _http = _client(tmp_path)
    due_id, fresh_id, due_live, fresh_live = uid(), uid(), uid(), uid()
    live_stamp = '2026-08-01T00:00:00+00:00'
    recent = datetime.now(timezone.utc).isoformat()
    with app.app_context():
        conn = app.db()
        _batch(conn, due_live, live_stamp)
        _batch(conn, fresh_live, recent)
        _recording(conn, due_id, due_live, status='awaiting_segments', video=False, stamp=live_stamp)
        _recording(conn, fresh_id, fresh_live, status='awaiting_segments', video=False, stamp=recent)
        conn.execute(
            '''UPDATE live_recordings SET reviewed_at=?, purge_after=? WHERE id=?''',
            (live_stamp, '2026-08-31T00:00:00+00:00', due_id))
        conn.commit()
    due, removed = _reviewed_row(app, due_id)
    assert due['reviewed_at'] == live_stamp
    assert due['purge_after'] == '2026-08-31T00:00:00+00:00'
    assert due_id in {item['id'] for item in removed}
    fresh, fresh_removed = _reviewed_row(app, fresh_id)
    assert fresh['reviewed_at'] is None
    assert fresh_id not in {item['id'] for item in fresh_removed}
    with app.app_context():
        status = app.db().execute('SELECT status FROM live_recordings WHERE id=?', (fresh_id,)).fetchone()['status']
    assert status == 'awaiting_segments'


def test_empty_ready_batches_start_retention_after_http_delete(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    app.config['BACKFILL_ANALYZE'] = lambda _app, _job: _analyzed()
    live = http.get(f"/api/batches/{batch['id']}", headers=H).json
    cleared = http.put(
        f"/api/batches/{batch['id']}", headers=H,
        json={'version': live['version'], 'candidates': []})
    assert cleared.status_code == 200 and cleared.json['candidates'] == []
    _link(http, recording, batch, photos)
    assert app.jobs.run_one(lane='backfill') is True
    supplement_id = http.get(f'/api/live/recordings/{recording}', headers=H).json['backfill']['batch_ids'][0]
    supplement = http.get(f'/api/batches/{supplement_id}', headers=H).json
    assert supplement['candidates']
    emptied = http.put(
        f'/api/batches/{supplement_id}', headers=H,
        json={'version': supplement['version'], 'candidates': []})
    assert emptied.status_code == 200 and emptied.json['candidates'] == []

    started, removed = _reviewed_row(app, recording)
    assert started['purge_after']
    assert recording not in {item['id'] for item in removed}
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    with app.app_context():
        app.db().execute('UPDATE batches SET updated_at=? WHERE id IN (?,?)', (old, batch['id'], supplement_id))
        app.db().execute(
            'UPDATE live_recordings SET reviewed_at=NULL, purge_after=NULL WHERE id=?', (recording,))
        app.db().commit()
    due, due_removed = _reviewed_row(app, recording)
    assert due['reviewed_at'] == old
    assert datetime.fromisoformat(due['purge_after']) - datetime.fromisoformat(old) == timedelta(days=30)
    assert recording in {item['id'] for item in due_removed}


def test_retention_compares_review_times_not_their_text(tmp_path):
    app, _http = _client(tmp_path)
    recording, early_id, late_id = uid(), uid(), uid()
    # 09:00+08 is 01:00Z, earlier than 02:00Z, but the text sorts the other way.
    early_text, late_text = '2026-10-12T09:00:00+08:00', '2026-10-12T02:00:00+00:00'
    with app.app_context():
        conn = app.db()
        _batch(conn, early_id, early_text)
        _batch(conn, late_id, late_text)
        _recording(conn, recording, early_id, stamp=early_text)
        conn.execute(
            '''INSERT INTO live_recording_batches(recording_id, batch_id, linked_at)
               VALUES(?,?,?)''',
            (recording, late_id, late_text))
        conn.commit()
    row, _removed = _reviewed_row(app, recording)
    assert row['reviewed_at'] == late_text


def test_unsaved_candidates_revoke_a_clock_started_by_an_empty_batch(tmp_path):
    app, _http = _client(tmp_path)
    recording, live_id = uid(), uid()
    stamp = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()
    with app.app_context():
        conn = app.db()
        _batch(conn, live_id, stamp)
        conn.execute("UPDATE batches SET candidates='[]' WHERE id=?", (live_id,))
        _recording(conn, recording, live_id, stamp=stamp)
        conn.commit()
    started, removed = _reviewed_row(app, recording)
    assert started['purge_after']
    assert recording not in {item['id'] for item in removed}
    with app.app_context():
        app.db().execute(
            'UPDATE batches SET candidates=? WHERE id=?',
            ('[{"id":"c","saved":false}]', live_id))
        app.db().commit()
    cleared, cleared_removed = _reviewed_row(app, recording)
    assert cleared['reviewed_at'] is None and cleared['purge_after'] is None
    assert recording not in {item['id'] for item in cleared_removed}


def test_batch_linked_after_backfill_is_realigned(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    app.config['BACKFILL_ANALYZE'] = lambda _app, _job: _analyzed()
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    view = http.get(f'/api/live/recordings/{recording}', headers=H).json
    supplement_id = view['backfill']['batch_ids'][0]
    assert '绿色盆栽' in {row['name'] for row in http.get(f'/api/batches/{supplement_id}', headers=H).json['candidates']}
    extra = _upload(http, 'orange', 'orange.jpg')
    created = http.post('/api/batches', json={
        'id': uid(), 'photos': [extra], 'location_id': UNLOCATED,
    }, headers=H)
    assert created.status_code == 201, created.json
    manual = http.post(f"/api/batches/{created.json['id']}/manual", headers=H)
    assert manual.status_code == 200, manual.json
    linked = http.post(f'/api/live/recordings/{recording}/batch', json={
        'batch_id': manual.json['id'],
        'captures': [{'photo_id': extra, 'offset_seconds': 20, 'item_index': 4, 'label': '绿色盆栽'}],
    }, headers=H)
    assert linked.status_code == 200, linked.json
    assert linked.json['backfill']['status'] == 'queued'
    assert app.jobs.run_one('backfill') is True
    names = {row['name'] for row in http.get(f'/api/batches/{supplement_id}', headers=H).json['candidates']}
    assert '绿色盆栽' not in names
    assert {'蓝色胶带', '白色充电器'} <= names


def test_reference_frame_does_not_fail_the_supplement_batch(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    plant = jpeg('yellow')
    uploaded = http.post(
        '/api/showcase/photos/reference',
        data={'photo': (io.BytesIO(plant), 'ref.jpg')}, headers=H)
    assert uploaded.status_code == 200, uploaded.json
    app.config['BACKFILL_ANALYZE'] = lambda _app, _job: _analyzed()
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    view = http.get(f'/api/live/recordings/{recording}', headers=H).json
    assert view['backfill']['status'] == 'ready'
    names = {row['name'] for row in http.get(
        f"/api/batches/{view['backfill']['batch_ids'][0]}", headers=H).json['candidates']}
    assert '绿色盆栽' not in names
    assert {'蓝色胶带', '白色充电器'} <= names


def test_backfill_progress_is_written_at_each_stage(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    seen = []

    def analyze(_app, job):
        from live_backfill import record_stage
        for stage in ('transcribe', 'segment', 'classify'):
            record_stage(app, job, stage, 'end')
            with app.app_context():
                seen.append(app.db().execute(
                    'SELECT progress FROM live_backfill_jobs WHERE id=?', (recording,)).fetchone()['progress'])
        return _analyzed()

    app.config['BACKFILL_ANALYZE'] = analyze
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    assert seen == [1, 2, 3]
    job = http.get(f'/api/jobs/backfill/{recording}', headers=H).json
    assert job['progress'] == {'completed': 4, 'total': 4}


def test_reclaimed_backfill_lease_drops_the_late_result(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    entered, release = threading.Event(), threading.Event()
    calls = {'n': 0}

    def analyze(_app, _job):
        calls['n'] += 1
        if calls['n'] == 1:
            entered.set()
            assert release.wait(5)
            return {'segments': [], 'candidates': []}
        return _analyzed()

    app.config['BACKFILL_ANALYZE'] = analyze
    _link(http, recording, batch, photos)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(app.jobs.run_one, 'backfill')
        assert entered.wait(5)
        with app.app_context():
            app.db().execute('UPDATE live_backfill_jobs SET started_at=0 WHERE id=?', (recording,))
            app.db().commit()
        assert pool.submit(app.jobs.run_one, 'backfill').result(timeout=5) is True
        release.set()
        assert first.result(timeout=5) is True
    view = http.get(f'/api/live/recordings/{recording}', headers=H).json
    assert view['backfill']['status'] == 'ready'
    assert view['backfill']['found'] == 3
    job = http.get(f'/api/jobs/backfill/{recording}', headers=H).json
    assert job['attempts'] == 2


def _review_ids(http):
    rows = http.get('/api/batches', headers=H).json
    return {
        row['id'] for row in rows
        if row['status'] != 'ready' or any(not candidate['saved'] for candidate in row['candidates'])
    }


def _requeue(http, recording, batch_id):
    again = http.post(
        f'/api/live/recordings/{recording}/batch', json={'batch_id': batch_id}, headers=H)
    assert again.status_code == 200, again.json
    assert again.json['backfill']['status'] == 'queued'
    return again.json


def test_realigned_backfill_withdraws_an_untouched_supplement(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    calls = {'n': 0}

    def analyze(_app, _job):
        calls['n'] += 1
        if calls['n'] == 1:
            return _analyzed()
        return {'segments': [], 'candidates': []}

    app.config['BACKFILL_ANALYZE'] = analyze
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    view = http.get(f'/api/live/recordings/{recording}', headers=H).json
    supplement_id = view['backfill']['batch_ids'][0]
    assert supplement_id in _review_ids(http)
    _requeue(http, recording, batch['id'])
    assert app.jobs.run_one('backfill') is True
    done = http.get(f'/api/live/recordings/{recording}', headers=H).json
    assert done['backfill']['batch_ids'] == []
    assert supplement_id not in _review_ids(http)
    assert http.get(f'/api/batches/{supplement_id}', headers=H).status_code == 404


def test_renamed_supplement_candidate_survives_realignment(tmp_path):
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    app.config['BACKFILL_ANALYZE'] = lambda _app, _job: _analyzed()
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    view = http.get(f'/api/live/recordings/{recording}', headers=H).json
    supplement_id = view['backfill']['batch_ids'][0]
    supplement = http.get(f'/api/batches/{supplement_id}', headers=H).json
    renamed = dict(supplement['candidates'][0])
    original = renamed['name']
    renamed['name'] = '用户改过的名称'
    saved = http.put(f'/api/batches/{supplement_id}', headers=H, json={
        'version': supplement['version'], 'candidates': [renamed, *supplement['candidates'][1:]],
    })
    assert saved.status_code == 200, saved.json
    _requeue(http, recording, batch['id'])
    assert app.jobs.run_one('backfill') is True
    again = http.get(f'/api/batches/{supplement_id}', headers=H).json
    names = [row['name'] for row in again['candidates']]
    assert '用户改过的名称' in names
    assert original not in names
    assert supplement_id in _review_ids(http)


def test_saved_supplement_is_kept_and_annotated(tmp_path):
    from inventory.batches.service import KEPT_SEED_NOTE
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    calls = {'n': 0}

    def analyze(_app, _job):
        calls['n'] += 1
        if calls['n'] == 1:
            return _analyzed()
        return {'segments': [], 'candidates': []}

    app.config['BACKFILL_ANALYZE'] = analyze
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    view = http.get(f'/api/live/recordings/{recording}', headers=H).json
    supplement_id = view['backfill']['batch_ids'][0]
    with app.app_context():
        row = app.db().execute('SELECT candidates FROM batches WHERE id=?', (supplement_id,)).fetchone()
        candidates = json.loads(row['candidates'])
        candidates[0]['saved'] = True
        app.db().execute(
            'UPDATE batches SET candidates=? WHERE id=?',
            (json.dumps(candidates, ensure_ascii=False), supplement_id))
        app.db().commit()
    _requeue(http, recording, batch['id'])
    assert app.jobs.run_one('backfill') is True
    kept = http.get(f'/api/batches/{supplement_id}', headers=H)
    assert kept.status_code == 200, kept.json
    assert KEPT_SEED_NOTE in kept.json['note']
    assert supplement_id in _review_ids(http)
    assert any(row['saved'] for row in kept.json['candidates'])
    assert supplement_id in http.get(f'/api/live/recordings/{recording}', headers=H).json['backfill']['batch_ids']


def _subset(*names):
    analyzed = _analyzed()
    analyzed['segments'] = [row for row in analyzed['segments'] if row['label'] in names]
    analyzed['candidates'] = [row for row in analyzed['candidates'] if row['name'] in names]
    return analyzed


def test_lost_backfill_lease_does_not_freeze_an_untouched_supplement(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from inventory.live.recordings import RETENTION_DAYS
    app, http = _client(tmp_path)
    photos, batch, recording = _ready(app, http)
    calls = {'n': 0}

    def analyze(_app, _job):
        calls['n'] += 1
        if calls['n'] == 1:
            return _analyzed()
        if calls['n'] == 2:
            return _subset('红色杯子', '蓝色胶带', '白色充电器')
        return _subset('蓝色胶带')

    entered, release = threading.Event(), threading.Event()
    gate = {'arm': False, 'held': False}

    def after_publish():
        if not gate['arm'] or gate['held']:
            return
        gate['held'] = True
        entered.set()
        assert release.wait(5)

    app.config['BACKFILL_ANALYZE'] = analyze
    app.config['BACKFILL_AFTER_PUBLISH'] = after_publish
    _link(http, recording, batch, photos)
    assert app.jobs.run_one('backfill') is True
    view = http.get(f'/api/live/recordings/{recording}', headers=H).json
    supplement_id = view['backfill']['batch_ids'][0]
    with app.app_context():
        conn = app.db()
        source = conn.execute('SELECT * FROM batches WHERE id=?', (supplement_id,)).fetchone()
        clone_id = uid()
        columns = list(source.keys())
        conn.execute(
            f"INSERT INTO batches({','.join(columns)}) VALUES({','.join('?' * len(columns))})",
            [clone_id if column == 'id' else source[column] for column in columns])
        fingerprint = conn.execute(
            'SELECT fingerprint FROM batch_seed_fingerprints WHERE batch_id=?',
            (supplement_id,)).fetchone()['fingerprint']
        conn.execute(
            'INSERT INTO batch_seed_fingerprints(batch_id, fingerprint) VALUES(?,?)',
            (clone_id, fingerprint))
        payload = json.loads(conn.execute(
            'SELECT result FROM live_backfill_jobs WHERE id=?', (recording,)).fetchone()['result'])
        payload['batch_ids'] = [*payload['batch_ids'], clone_id]
        conn.execute(
            'UPDATE live_backfill_jobs SET result=? WHERE id=?',
            (json.dumps(payload, ensure_ascii=False), recording))
        conn.commit()
    _requeue(http, recording, batch['id'])
    gate['arm'] = True
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(app.jobs.run_one, 'backfill')
        assert entered.wait(5)
        with app.app_context():
            app.db().execute(
                'UPDATE live_backfill_jobs SET started_at=0 WHERE id=?', (recording,))
            app.db().commit()
        assert pool.submit(app.jobs.run_one, 'backfill').result(timeout=5) is True
        release.set()
        assert first.result(timeout=5) is True
    done = http.get(f'/api/live/recordings/{recording}', headers=H).json
    assert done['backfill']['status'] == 'ready'
    assert done['backfill']['batch_ids'] == [supplement_id]
    assert clone_id not in done['backfill']['batch_ids']
    names = {row['name'] for row in http.get(f'/api/batches/{supplement_id}', headers=H).json['candidates']}
    assert names == {'蓝色胶带'}
    assert http.get(f'/api/batches/{clone_id}', headers=H).status_code == 404
    stamp = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()

    def save(batch_id):
        with app.app_context():
            row = app.db().execute('SELECT candidates FROM batches WHERE id=?', (batch_id,)).fetchone()
            candidates = json.loads(row['candidates'] or '[]')
            for candidate in candidates:
                candidate['saved'] = True
            app.db().execute(
                'UPDATE batches SET candidates=?, status=?, updated_at=? WHERE id=?',
                (json.dumps(candidates, ensure_ascii=False), 'ready', stamp, batch_id))
            app.db().commit()

    save(batch['id'])
    waiting, removed = _reviewed_row(app, recording)
    assert waiting['purge_after'] is None and removed == []
    save(supplement_id)
    reviewed, removed = _reviewed_row(app, recording)
    assert removed == []
    assert reviewed['reviewed_at'] == stamp
    assert datetime.fromisoformat(reviewed['purge_after']) - datetime.fromisoformat(stamp) == timedelta(days=RETENTION_DAYS)
