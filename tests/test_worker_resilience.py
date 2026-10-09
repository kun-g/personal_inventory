"""Workers survive transient failures; every notification follows its transaction."""
import sqlite3
import threading
from unittest.mock import Mock

import pytest
from flask import has_app_context

from app import create_app
from test_app import H, payload, uid


@pytest.mark.parametrize('worker_name', ['inventory-vision', 'inventory-batches', 'inventory-showcases'])
def test_worker_logs_database_failure_and_continues(tmp_path, monkeypatch, caplog, worker_name):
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
    app = create_app(tmp_path / 'data', testing=False)
    original_db = app.db
    calls = 0
    def intermittent_db():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sqlite3.OperationalError('database is locked')
        return original_db()
    monkeypatch.setattr(app, 'db', intermittent_db)
    with pytest.raises(StopWorker):
        targets[worker_name]()
    assert calls >= 2
    assert any(record.exc_info and 'database is locked' in str(record.exc_info[1]) for record in caplog.records)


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
