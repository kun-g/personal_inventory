"""PR #72: preserve scheduling, rollback and publication semantics."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import threading

import pytest

from app import create_app
from inventory.models.errors import ModelError, encode_failure
from inventory.models.fake import FakeVisionModel
from test_app import H, app, client, location, payload, photo, uid
from test_jobs import collect, pending_photo, status


def feedback_job(client, location):
    batch = collect(client, location, [photo(client)[0]])
    manual = client.post('/api/batches/' + batch['id'] + '/manual', headers=H).json
    request = {'operation_id': uid(), 'version': manual['version'], 'opinion': '核对',
               'candidate_ids': [manual['candidates'][0]['id']]}
    queued = client.post('/api/batches/' + batch['id'] + '/feedback', headers=H, json=request).json
    return queued, request


def test_showcase_does_not_block_new_preview(app, client, location):
    client.post('/api/items', json={**payload(client, location), 'identity': 'confirmed'}, headers=H)
    entered, release, released = threading.Event(), threading.Event(), []
    def cutter(*_):
        entered.set()
        released.append(release.wait(5))
        return {'instance_count': 0}
    app.config['CUTOUT_PROCESSOR'] = cutter
    with ThreadPoolExecutor(max_workers=2) as pool:
        cutout = pool.submit(app.jobs.run_one, lane='showcase')
        try:
            assert entered.wait(1), 'showcase needs its own worker lane'
            upload = pending_photo(client)
            preview = pool.submit(app.jobs.run_one, lane='preview')
            assert preview.result(timeout=2)
            assert not cutout.done()
            assert status(client, upload['job'])['status'] == 'ready'
        finally:
            release.set()
        assert cutout.result(timeout=2)
    # A processor exception only fails the showcase job, which this test does not read; check the wait here.
    assert released == [True]


def test_single_is_claimed_within_two_rounds_despite_batch_backlog(app, client, location):
    item = client.post('/api/items', json=payload(client, location), headers=H).json
    ref = client.get('/api/items/' + item['id'] + '/recognition').json['job']
    with app.app_context(), app.db() as conn:
        conn.executemany('''INSERT INTO batches(id,photos,location_id,status,created_at,updated_at)
            VALUES(?,?,?,'queued','now','now')''',
            [(uid(), json.dumps(item['photos']), location) for _ in range(5)])
    app.model_context.model = FakeVisionModel(ModelError('not_configured', retryable=False))
    for _ in range(2):
        assert app.jobs.run_one(lane='model')
    assert status(client, ref)['status'] == 'failed'
    with app.app_context():
        assert app.db().execute("SELECT count(*) FROM batches WHERE status='queued'").fetchone()[0] >= 3


def test_feedback_publication_storage_failure_rolls_back_and_allows_retry(app, client, location, monkeypatch):
    # Failing on the ready status, after the candidates are written, also checks that
    # the candidate write rolls back.
    queued, request = feedback_job(client, location)
    app.model_context.model = FakeVisionModel({'items': [
        {'name': 'new candidate', 'model': '', 'category': '', 'notes': '', 'photo_indices': [1]}]})
    real_db = app.db
    failed = []
    class Connection:
        def __init__(self, conn):
            self.conn = conn
        def __enter__(self):
            self.conn.__enter__()
            return self
        def __exit__(self, *args):
            return self.conn.__exit__(*args)
        def __getattr__(self, name):
            return getattr(self.conn, name)
        def execute(self, sql, *args):
            publishing = sql.startswith('UPDATE batch_feedback SET status=?') and args[0][0] == 'ready'
            if publishing and not failed:
                failed.append(self.conn.in_transaction)
                raise sqlite3.OperationalError('PRIVATE storage path')
            return self.conn.execute(sql, *args)
    monkeypatch.setattr(app, 'db', lambda: Connection(real_db()))
    assert app.jobs.run_one('feedback')
    assert failed == [True]
    job = status(client, queued['job'])
    assert job['status'] == 'failed' and job['error_code'] == 'storage_unavailable'
    assert 'PRIVATE' not in json.dumps(job)
    current = client.get('/api/batches/' + queued['id']).json
    assert current['candidates'] == queued['candidates'] and current['version'] == queued['version']
    retried = client.post('/api/batches/' + queued['id'] + '/feedback', headers=H,
        json={**request, 'operation_id': uid(), 'version': current['version']})
    assert retried.status_code == 202 and retried.json['job']['status'] == 'queued'


def test_stale_preview_cannot_publish_while_new_attempt_is_rendering(app, client):
    upload = pending_photo(client)
    entered, release, released = threading.Event(), threading.Event(), []
    new_entered, new_release = threading.Event(), threading.Event()
    def old_render(_):
        entered.set()
        released.append(release.wait(5))
        return b'old preview'
    def new_render(_):
        new_entered.set()
        assert new_release.wait(5)
        return b'new preview'
    app.config['PREVIEW_PROCESSOR'] = old_render
    path = app.config['DATA_DIR'] / 'photos' / upload['id']
    with ThreadPoolExecutor(max_workers=2) as pool:
        old = pool.submit(app.jobs.run_one, 'preview')
        try:
            assert entered.wait(2)
            restarted = create_app(app.config['DATA_DIR'], testing=True, start_workers=True)
            restarted.config['PREVIEW_PROCESSOR'] = new_render
            new = pool.submit(restarted.jobs.run_one, 'preview')
            assert new_entered.wait(2)
            release.set()
            assert old.result(timeout=2)
            assert not path.exists(), 'stale output must never reach the preview path'
            assert status(client, upload['job'])['status'] == 'running'
        finally:
            release.set()
            new_release.set()
        assert new.result(timeout=2)
    # The stale attempt's outcome is dropped, so check the wait here.
    assert released == [True]
    assert path.read_bytes() == b'new preview'
    assert status(client, upload['job'])['attempts'] == 2


@pytest.mark.parametrize('ran', [False, True])
def test_superseded_feedback_only_counts_a_run_when_result_or_error_exists(app, client, location, ran):
    queued, _ = feedback_job(client, location)
    with app.app_context(), app.db() as conn:
        conn.execute("UPDATE batch_feedback SET status='superseded',error=? WHERE id=?",
                     (encode_failure(ModelError('network')) if ran else None, queued['job']['id']))
    result = status(client, queued['job'])
    assert result['status'] == 'cancelled' and result['attempts'] == int(ran)
