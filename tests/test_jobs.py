"""Unified scheduling and read-only status using temporary data and fake models."""
import io
import json
from concurrent.futures import ThreadPoolExecutor
import threading

import anyio
import httpx
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image
import pytest

from app import create_app
from inventory.models.errors import ModelError
from inventory.models.fake import FakeVisionModel
from inventory_mcp import InventoryClient, create_server
from test_app import H, app, client, location, payload, photo, uid


def pending_photo(client):
    image = io.BytesIO()
    Image.new('RGB', (12, 12), 'orange').save(image, 'PNG')
    reply = client.post('/api/photos', data={'photo': (io.BytesIO(image.getvalue()), 'photo.png')}, headers=H)
    assert reply.status_code == 200
    return reply.json


def collect(client, location, photos):
    reply = client.post('/api/batches', json={'id': uid(), 'location_id': location, 'photos': photos}, headers=H)
    assert reply.status_code == 201
    return reply.json


def status(client, ref):
    reply = client.get('/api/jobs/' + ref['kind'] + '/' + ref['id'])
    assert reply.status_code == 200
    return reply.json


@pytest.mark.parametrize('kind', ['recognition', 'batch', 'feedback', 'showcase'])
def test_dependencies_wait_without_attempt_and_preview_completion_wakes_lanes(app, client, location, kind):
    upload = pending_photo(client)
    pid = upload['id']
    if kind == 'batch' or kind == 'feedback':
        batch = collect(client, location, [pid])
        ref = batch['job']
        if kind == 'feedback':
            manual = client.post('/api/batches/' + batch['id'] + '/manual', headers=H).json
            reply = client.post('/api/batches/' + batch['id'] + '/feedback', headers=H, json={
                'operation_id': uid(), 'version': manual['version'], 'opinion': '核对',
                'candidate_ids': [manual['candidates'][0]['id']]})
            ref = reply.json['job']
    else:
        item = client.post('/api/items', json={'id': uid(), 'operation_id': uid(), 'name': '测试',
            'photos': [pid], 'location_id': location}, headers=H).json
        if kind == 'recognition':
            ref = client.get('/api/items/' + item['id'] + '/recognition').json['job']
        else:
            ref = client.post('/api/items/' + item['id'] + '/showcase/retry', headers=H, json={
                'operation_id': uid(), 'reason': '测试', 'photo_id': pid}).json['job']
            app.config['CUTOUT_PROCESSOR'] = lambda *_: {'instance_count': 0}
    waiting = status(client, ref)
    assert waiting['status'] == 'waiting' and waiting['attempts'] == 0
    assert not app.jobs.run_one(kind)
    for event in app.jobs.events.values():
        event.clear()
    assert app.jobs.run_one('preview')
    assert all(event.is_set() for event in app.jobs.events.values())
    assert status(client, ref)['status'] == 'queued'
    app.model_context.model = FakeVisionModel(ModelError('not_configured', retryable=False))
    assert app.jobs.run_one(kind)
    assert status(client, ref)['attempts'] == 1


def test_retry_clock_exact_boundaries_and_exhaustion(app, client, location, monkeypatch, caplog):
    clock = [100.0]
    monkeypatch.setattr(app.jobs, 'clock', lambda: clock[0])
    model = app.model_context.model = FakeVisionModel(ModelError('network'))
    ref = collect(client, location, [photo(client)[0]])['job']
    assert app.jobs.run_one('batch')
    first = status(client, ref)
    assert first['status'] == 'retrying' and first['attempts'] == 1
    assert first['retry_at'] == 105 and first['error_code'] == 'model_unavailable' and first['retry'] == 'wait'
    clock[0] = 104.999
    assert not app.jobs.run_one('batch') and len(model.calls) == 1
    clock[0] = 105
    assert app.jobs.run_one('batch')
    assert status(client, ref)['retry_at'] == 120
    clock[0] = 119.999
    assert not app.jobs.run_one('batch')
    clock[0] = 120
    assert app.jobs.run_one('batch')
    last = status(client, ref)
    assert last['status'] == 'failed' and last['attempts'] == 3 and last['retry_at'] is None
    assert not app.jobs.run_one('batch') and len(model.calls) == 3
    assert ref['id'] in caplog.text


def test_permanent_model_errors_do_not_schedule_retry(app, client, location):
    # The code and Retry only read retryable, never the reason.
    app.model_context.model = FakeVisionModel(ModelError('http_400', retryable=False))
    ref = collect(client, location, [photo(client)[0]])['job']
    assert app.jobs.run_one('batch') and not app.jobs.run_one('batch')
    failure = status(client, ref)
    assert (failure['status'], failure['error_code'], failure['retry'], failure['retry_at']) == (
        'failed', 'model_rejected', 'never', None)
    assert failure['attempts'] == 1


def test_single_recognition_stops_after_transient_failure(app, client, location):
    app.model_context.model = FakeVisionModel(ModelError('network'))
    item = client.post('/api/items', json=payload(client, location), headers=H).json
    ref = client.get('/api/items/' + item['id'] + '/recognition').json['job']
    assert app.jobs.run_one('recognition') and not app.jobs.run_one('recognition')
    assert status(client, ref)['status'] == 'failed'
    assert status(client, ref)['retry_at'] is None
    assert len(app.model_context.model.calls) == 1


def test_query_is_authenticated_read_only_and_reports_preview_failure(app, client, monkeypatch):
    ref = pending_photo(client)['job']
    path = '/api/jobs/preview/' + ref['id']
    assert app.test_client().get(path).status_code == 401
    statements = []
    original = app.db
    def traced():
        conn = original()
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(app, 'db', traced)
    for _ in range(2):
        assert client.get(path).json['status'] == 'queued'
    assert not any(sql.startswith(('UPDATE', 'INSERT', 'DELETE', 'BEGIN', 'CREATE')) for sql in statements)
    assert client.get('/api/jobs/other/nope').status_code == 404
    assert client.get('/api/jobs/preview/nope').status_code == 404
    def broken(_):
        raise ValueError('private input')
    app.config['PREVIEW_PROCESSOR'] = broken
    assert app.jobs.run_one('preview')
    failed = client.get(path).json
    assert failed['error_code'] == 'preview_failed' and failed['retry'] == 'never'
    assert failed['progress'] == {'completed': 0, 'total': 1}
    assert 'private input' not in json.dumps(failed)
    assert client.get('/api/photos/status').json[0]['error'] == failed['error']


def test_feedback_precedes_fair_batch_and_single_scheduling(app, client, location):
    pid = photo(client)[0]
    batch = collect(client, location, [pid])
    manual = client.post('/api/batches/' + batch['id'] + '/manual', headers=H).json
    feedback = client.post('/api/batches/' + batch['id'] + '/feedback', headers=H, json={
        'operation_id': uid(), 'version': manual['version'], 'opinion': '核对',
        'candidate_ids': [manual['candidates'][0]['id']]}).json['job']
    another = collect(client, location, [pending_photo(client)['id']])
    assert app.jobs.run_one('preview')
    client.post('/api/items', json={'id': uid(), 'operation_id': uid(), 'name': '测试',
        'photos': [pid], 'location_id': location}, headers=H)
    app.model_context.model = FakeVisionModel(ModelError('not_configured', retryable=False))
    assert app.jobs.run_one(lane='model')
    assert status(client, feedback)['status'] == 'failed'
    assert status(client, another['job'])['status'] == 'queued'
    assert app.jobs.run_one(lane='model')
    assert app.jobs.run_one(lane='model')
    assert status(client, another['job'])['status'] == 'failed'
    assert not app.jobs.run_one(lane='model')


def test_manual_cancellation_survives_restart_and_late_completion(app, client, location):
    ref = collect(client, location, [photo(client)[0]])['job']
    entered, release, released = threading.Event(), threading.Event(), []
    def model(*_):
        entered.set()
        released.append(release.wait(5))
        return {'items': [{'name': 'AI', 'model': '', 'category': '', 'notes': '', 'photo_indices': [1]}]}
    app.model_context.model = FakeVisionModel(model)
    with ThreadPoolExecutor() as pool:
        work = pool.submit(app.jobs.run_one, 'batch')
        try:
            assert entered.wait(3)
            manual = client.post('/api/batches/' + ref['id'] + '/manual', headers=H).json
            assert manual['status'] == 'ready'  # Legacy workspace contract.
            assert manual['job']['status'] == 'cancelled'
            assert status(client, ref)['status'] == 'cancelled'
        finally:
            release.set()
        assert work.result(timeout=5)
    # The cancelled job discards whatever the model does, so check the wait here.
    assert released == [True]
    assert client.get('/api/batches/' + ref['id']).json['candidates'] == manual['candidates']
    restarted = create_app(app.config['DATA_DIR'], testing=True)
    assert restarted.jobs.get('batch', ref['id'])['status'] == 'cancelled'


def test_mcp_get_job_is_read_only_and_uses_exact_task_ref(app, client, tmp_path):
    ref = pending_photo(client)['job']
    app.config['NO_AUTH'] = True
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))
    async def flow():
        async with create_connected_server_and_client_session(create_server(inventory)) as session:
            tool = next(t for t in (await session.list_tools()).tools if t.name == 'get_job')
            assert tool.annotations.readOnlyHint and tool.annotations.idempotentHint
            result = await session.call_tool('get_job', {'kind': ref['kind'], 'job_id': ref['id']})
            assert not result.isError
            value = json.loads(result.content[0].text)
            assert value['status'] == 'queued'
            assert value['attempts'] == 0
    try:
        anyio.run(flow)
    finally:
        inventory.close()
    assert app.jobs.run_one('preview')


def test_restart_keeps_retry_deadline_and_attempt_count(app, client, location):
    ref = collect(client, location, [photo(client)[0]])['job']
    app.model_context.model = FakeVisionModel(ModelError('network'))
    app.jobs.clock = lambda: 100.0
    assert app.jobs.run_one('batch')
    before = status(client, ref)
    restarted = create_app(app.config['DATA_DIR'], testing=True, start_workers=True)
    restarted.jobs.clock = lambda: 104.999
    restarted.model_context.model = FakeVisionModel({'items': [
        {'name': '设备', 'model': '', 'category': '', 'notes': '', 'photo_indices': [1]}]})
    assert restarted.jobs.get('batch', ref['id']) == before
    assert not restarted.jobs.run_one('batch')
    restarted.jobs.clock = lambda: 105.0
    assert restarted.jobs.run_one('batch')
    ready = restarted.jobs.get('batch', ref['id'])
    assert ready['status'] == 'ready' and ready['attempts'] == 2 and ready['retry_at'] is None
    assert ready['progress'] == {'completed': 1, 'total': 1}
    assert len(restarted.model_context.model.calls) == 1
