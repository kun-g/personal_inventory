"""Workers survive transient failures; every notification follows its transaction."""
import sqlite3
import threading
from unittest.mock import Mock

import pytest
from flask import has_app_context

from app import create_app
from test_app import H, payload, uid


@pytest.mark.parametrize('worker_name', [
    'inventory-preview', 'inventory-model', 'inventory-showcase', 'inventory-backfill'])
@pytest.mark.parametrize('error_type', [sqlite3.OperationalError, RuntimeError])
def test_worker_logs_database_failure_and_continues(tmp_path, monkeypatch, caplog, worker_name, error_type):
    targets = {}
    class CapturedThread:
        def __init__(self, *, target, name, **kwargs):
            targets[name] = target
        def start(self):
            pass
    class StopWorker(BaseException):
        pass
    real_event = threading.Event
    def event():
        value = real_event()
        waits = 0
        def wait(timeout):
            nonlocal waits
            waits += 1
            if waits == 2:
                raise StopWorker()
            return False
        value.wait = wait
        return value
    monkeypatch.setattr(threading, 'Thread', CapturedThread)
    monkeypatch.setattr(threading, 'Event', event)
    app = create_app(tmp_path / 'data', testing=False, start_workers=True)
    original_db = app.db
    calls = 0
    def intermittent_db():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise error_type('database is locked')
        return original_db()
    monkeypatch.setattr(app, 'db', intermittent_db)
    with pytest.raises(StopWorker):
        targets[worker_name]()
    assert calls >= 2
    record = next(record for record in caplog.records if 'frames=' in record.msg)
    assert record.exc_info is None and 'database is locked' not in caplog.text
    assert error_type.__name__ in caplog.text
    assert any(frame['function'] == 'intermittent_db' for frame in record.args[2])


def test_enqueue_notifications_only_after_commit(tmp_path, monkeypatch):
    real_event = threading.Event
    events = []
    application = None
    def event():
        value = real_event()
        def set_event():
            if application is not None and has_app_context():
                assert not application.db().in_transaction, 'worker woke before commit'
        value.set = Mock(side_effect=set_event)
        events.append(value)
        return value
    monkeypatch.setattr(threading, 'Event', event)
    application = create_app(tmp_path / 'data', testing=True)
    client = application.test_client()
    with client.session_transaction() as session:
        session['authenticated'] = True
    loc = uid()
    client.post('/api/locations', json={'id': loc, 'name': '测试', 'code': 'TEST'}, headers=H)
    data = {**payload(client, loc), 'identity': 'confirmed'}
    client.post('/api/items', json=data, headers=H)
    for route in [f"/api/items/{data['id']}/recognition", f"/api/agent/items/{data['id']}/recognition"]:
        assert client.post(route, json={'operation_id': uid(), 'reason': '识别'}, headers=H).status_code == 202
    for route in ['/api/batches', '/api/agent/batches']:
        assert client.post(route, json={'id': uid(), 'photos': data['photos'], 'location_id': loc,
            'operation_id': uid(), 'reason': '收集',
            **({'source_item_id': data['id']} if '/agent/' in route else {})}, headers=H).status_code in (200, 201)
    before = sum(value.set.call_count for value in events)
    with application.app_context():
        conn = application.db()
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('UPDATE items SET version=version+1 WHERE id=?', (data['id'],))
        application.enqueue_recognition_in_transaction(conn, data['id'])
        conn.rollback()
    assert sum(value.set.call_count for value in events) == before


def test_cli_factory_preserves_running_tasks_and_starts_no_workers(tmp_path, monkeypatch):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    with app.app_context(), app.db() as conn:
        conn.execute("INSERT INTO locations(id,code,name,created_at) VALUES('location','TEST','test','now')")
        conn.execute("""INSERT INTO items(id,name,location_id,precision,unit,created_at,updated_at)
            VALUES('item','test','location','unknown','件','now','now')""")
        conn.execute("INSERT INTO photo_jobs(id,original,status) VALUES('photo','original','running')")
        conn.execute("INSERT INTO recognition_jobs VALUES('job','item',1,'[]','running',NULL,NULL,'fake','now','now')")
        conn.execute("INSERT INTO batches(id,photos,location_id,status,created_at,updated_at) VALUES('batch','[]','location','running','now','now')")
        conn.execute("INSERT INTO batch_feedback VALUES('feedback','batch','[]','opinion','running','{}',NULL,NULL,'now','now')")
        conn.execute("INSERT INTO showcase_jobs(photo_id,status,background,started_at) VALUES('photo','running','studio',0)")
        conn.execute("""INSERT INTO live_recordings(
            id,status,slice_mode,started_at,error,created_at,updated_at)
            VALUES('recording','ready','A','now','','now','now')""")
        conn.execute("""INSERT INTO live_backfill_jobs(id,status,created_at,updated_at)
            VALUES('recording','running','now','now')""")
    started = []
    class CapturedThread:
        def __init__(self, *, name, **kwargs):
            self.name = name
        def start(self):
            started.append(self.name)
    monkeypatch.setattr(threading, 'Thread', CapturedThread)
    cli = create_app(tmp_path / 'data', password='test')
    assert started == []
    with cli.app_context():
        for table in ('photo_jobs', 'recognition_jobs', 'batches', 'batch_feedback', 'showcase_jobs', 'live_backfill_jobs'):
            assert cli.db().execute(f'SELECT status FROM {table}').fetchone()[0] == 'running'
    service = create_app(tmp_path / 'data', password='test', start_workers=True)
    assert set(started) == {'inventory-preview', 'inventory-model', 'inventory-showcase', 'inventory-backfill'}
    with service.app_context():
        for table in ('photo_jobs', 'recognition_jobs', 'batches', 'batch_feedback', 'showcase_jobs', 'live_backfill_jobs'):
            assert service.db().execute(f'SELECT status FROM {table}').fetchone()[0] == 'queued'
