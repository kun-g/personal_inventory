"""Recording backfill proposes missed items without touching the live batch."""
import io
import json
import uuid

from PIL import Image

from app import create_app
from inventory.context import Context
from inventory.db import connect
from inventory.errors import DomainError
from inventory.live.align import coverage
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
    assert app.jobs.run_one('backfill') is True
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

    with app.app_context():
        app.db().execute(
            "UPDATE live_backfill_jobs SET status='queued', attempts=0, error=NULL WHERE id=?", (recording,))
        app.db().commit()
    assert app.jobs.run_one('backfill') is True
    with app.app_context():
        extra = app.db().execute('SELECT COUNT(*) AS n FROM batches WHERE id!=?', (batch['id'],)).fetchone()['n']
    assert extra == 1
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
