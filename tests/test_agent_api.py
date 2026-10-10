"""Additive API contracts, audit snapshots, concurrency and legacy compatibility."""
from inventory.models.fake import FakeVisionModel
import json
from concurrent.futures import ThreadPoolExecutor

from test_app import H, app, client, location, payload, uid

import pytest


@pytest.fixture(autouse=True, params=['legacy', 'header'])
def mcp_entrypoint(request, monkeypatch):
    """Run the historical behavior suite through both compatible entry points."""
    if request.param == 'header':
        from flask.testing import FlaskClient
        original = FlaskClient.open

        def canonical(self, *args, **kwargs):
            if args and isinstance(args[0], str) and args[0].startswith('/api/agent/'):
                args = ('/api/' + args[0].removeprefix('/api/agent/'), *args[1:])
                kwargs['headers'] = {**kwargs.get('headers', {}), 'X-Inventory-Actor': 'mcp'}
            return original(self, *args, **kwargs)

        monkeypatch.setattr(FlaskClient, 'open', canonical)


def test_agent_create_and_legacy_reason(client, location):
    data = payload(client, location)
    data['reason'] = '核对照片新建'
    result = client.post('/api/agent/items', json=data, headers=H)
    assert result.status_code == 201
    assert client.post('/api/agent/items', json=data, headers=H).json == result.json
    history = client.get(f"/api/items/{data['id']}/history").json
    assert len(history) == 1 and history[0]['reason'] == '[agent] 核对照片新建'
    assert history[0]['before_json'] is None
    receipt = client.get(f"/api/agent/operations/{data['operation_id']}").json
    assert receipt == {'kind': 'create', 'result': result.json}
    assert client.post('/api/agent/items', json={**data, 'reason': 'different'}, headers=H).status_code == 409
    legacy = {**data, 'id': uid(), 'operation_id': uid()}
    assert client.post('/api/items', json=legacy, headers=H).status_code == 201
    assert client.get(f"/api/items/{legacy['id']}/history").json[0]['reason'] == '首次登记'


def test_revert_snapshot_and_agent_creation(app, client, location):
    data = {**payload(client, location), 'reason': '[agent] 新登记'}
    original = client.post('/api/agent/items', json=data, headers=H).json
    create_history = client.get(f"/api/items/{data['id']}/history").json[0]['id']
    edited = client.put(f"/api/items/{data['id']}", headers=H, json={
        **original, 'operation_id': uid(), 'reason': '[agent] 改分类', 'category': '开发板与模块/开发板',
        'quantity': None, 'precision': 'unknown', 'photos': []}).json
    edit_history = client.get(f"/api/items/{data['id']}/history").json[0]['id']
    revert = {'history_id': edit_history, 'version': edited['version'], 'operation_id': uid(), 'reason': '恢复修改'}
    path = f"/api/items/{data['id']}/revert"
    assert client.post(path, json={**revert, 'version': 1}, headers=H).status_code == 409
    response = client.post(path, json=revert, headers=H)
    assert response.status_code == 200
    assert {k: v for k, v in response.json.items() if k not in ('version', 'updated_at')} == {
        k: v for k, v in original.items() if k not in ('version', 'updated_at')}
    assert response.json['version'] == 3
    assert client.post(path, json=revert, headers=H).json == response.json
    history = client.get(f"/api/items/{data['id']}/history").json
    assert len(history) == 3 and history[0]['actor'] == 'web'
    assert history[0]['reason'] == f'恢复修改 (revert #{edit_history})'
    assert json.loads(history[0]['before_json']) == edited
    assert json.loads(history[0]['after_json']) == response.json
    other = {**payload(client, location), 'reason': '另一个物品'}
    client.post('/api/agent/items', json=other, headers=H)
    assert client.post(f"/api/items/{other['id']}/revert", json={
        **revert, 'operation_id': uid(), 'version': 1}, headers=H).status_code == 404
    dispose = {**revert, 'history_id': create_history, 'version': 3, 'operation_id': uid()}
    def post(_):
        with app.test_client() as concurrent:
            with concurrent.session_transaction() as session:
                session['authenticated'] = True
            return concurrent.post(path, json=dispose, headers=H)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(post, range(4)))
    assert all(r.status_code == 200 and r.json == results[0].json for r in results)
    assert results[0].json['condition'] == 'disposed'
    assert results[0].json['photos'] == original['photos']
    assert len(client.get('/api/items').json) == 2
    assert len(client.get(f"/api/items/{data['id']}/history").json) == 4


def test_revert_rejects_legacy_creation_and_bad_inputs(client, location):
    data = payload(client, location)
    client.post('/api/items', json=data, headers=H)
    history_id = client.get(f"/api/items/{data['id']}/history").json[0]['id']
    path = f"/api/items/{data['id']}/revert"
    args = dict(history_id=history_id, version=1, operation_id=uid(), reason='撤销')
    assert client.post(path, json=args, headers=H).status_code == 400
    for value in [None, True, 0, '1']:
        assert client.post(path, json={**args, 'history_id': value}, headers=H).status_code == 400
    assert client.post(path, json={**args, 'reason': ''}, headers=H).status_code == 400
    assert client.post(path, json=args).status_code == 403
    client.post('/api/logout', headers=H)
    assert client.post(path, json=args, headers=H).status_code == 401
    assert client.get(f"/api/agent/operations/{data['operation_id']}").status_code == 401


def test_agent_commit_audit(app, client, location):
    data = payload(client, location)
    batch = client.post('/api/batches', json={'id': uid(), 'photos': data['photos'], 'location_id': location}, headers=H).json
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: [dict(name='元件', photo_indices=[1])])
    assert app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    batch['candidates'][0]['selected'] = True
    args = {'version': batch['version'], 'candidate_ids': [batch['candidates'][0]['id']], 'operation_id': uid(), 'reason': '核对入库'}
    path = '/api/agent/batches/' + batch['id'] + '/commit'
    result = client.post(path, json=args, headers=H)
    assert result.status_code == 200
    assert client.post(path, json=args, headers=H).json == result.json
    item_id = batch['candidates'][0]['id']
    history = client.get(f'/api/items/{item_id}/history').json
    assert len(history) == 1 and history[0]['reason'] == '[agent] 核对入库'
    assert client.post(f'/api/items/{item_id}/revert', json={
        'history_id': history[0]['id'], 'operation_id': uid(), 'version': 1, 'reason': '撤回入库'}, headers=H).json['condition'] == 'disposed'


def test_agent_commit_atomic_rollback_and_version(app, client, location):
    data = payload(client, location)
    batch = client.post('/api/batches', json={'id': uid(), 'photos': data['photos'], 'location_id': location}, headers=H).json
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: [dict(name='A', photo_indices=[1]), dict(name='B', photo_indices=[1])])
    app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    ids = [r['id'] for r in batch['candidates']]
    args = dict(version=batch['version'], candidate_ids=ids, operation_id=uid(), reason='核对入库',
                changes={ids[1]: {'location_id': uid()}})
    path = '/api/agent/batches/' + batch['id'] + '/commit'
    assert client.post(path, json=args, headers=H).status_code == 400
    assert client.get('/api/items').json == []
    assert client.get('/api/batches/' + batch['id']).json == batch
    assert client.get('/api/agent/operations/' + args['operation_id']).status_code == 404
    assert client.post(path, json={**args, 'changes': {}, 'version': 0}, headers=H).status_code == 409
    assert client.post(path, json={**args, 'changes': {}, 'candidate_ids': [ids[0]]}, headers={**H, 'Origin': 'http://other.test'}).status_code == 403
    result = client.post(path, json={**args, 'changes': {}, 'candidate_ids': [ids[0]]}, headers=H)
    assert result.status_code == 200
    assert result.json['candidates'][1] == batch['candidates'][1]
    assert len(client.get('/api/items').json) == 1


def test_agent_recognition_receipt(app, client, location, monkeypatch):
    app.model_context.model.name = 'test-agent-vision-model'
    data = {**payload(client, location), 'identity': 'confirmed'}
    client.post('/api/items', json=data, headers=H)
    args = {'operation_id': uid(), 'reason': '[agent] 识别'}
    path = f"/api/agent/items/{data['id']}/recognition"
    result = client.post(path, json=args, headers=H)
    assert result.status_code == 202
    assert result.json['model'] == 'test-agent-vision-model'
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: {'name': '测试器件', 'category': '其他', 'model': '', 'evidence': '', 'uses': '', 'uncertainty': '', 'confidence': 'low'})
    assert app.run_recognition_job()
    current = client.get(f"/api/items/{data['id']}/recognition").json
    assert current['status'] == 'ready' and current['model'] == 'test-agent-vision-model'
    assert client.post(path, json=args, headers=H).json == result.json
    assert client.post(path, json={**args, 'reason': '另一个操作'}, headers=H).status_code == 409
    assert client.post(path, json={**args, 'operation_id': uid()}, headers=H).json['id'] == result.json['id']
    with app.app_context():
        assert app.db().execute('SELECT count(*) FROM recognition_jobs').fetchone()[0] == 1


def test_agent_candidate_id_collision_is_structured_and_atomic(app, client, location):
    data = payload(client, location)
    batch = client.post('/api/batches', json={'id': uid(), 'photos': data['photos'], 'location_id': location}, headers=H).json
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: [dict(name='A', photo_indices=[1]), dict(name='B', photo_indices=[1])])
    assert app.run_batch_job()
    batch = client.get('/api/batches/' + batch['id']).json
    ids = [r['id'] for r in batch['candidates']]
    existing = client.post('/api/items', json={**data, 'id': ids[1]}, headers=H).json
    args = dict(version=batch['version'], candidate_ids=ids, operation_id=uid(), reason='核对')
    result = client.post('/api/agent/batches/' + batch['id'] + '/commit', json=args, headers=H)
    assert result.status_code == 409 and result.json['error'] == '候选编号已使用'
    assert client.get('/api/items').json == [existing]
    assert client.get('/api/batches/' + batch['id']).json['version'] == batch['version']
    assert client.get('/api/agent/operations/' + args['operation_id']).status_code == 404


def test_agent_collect_receipt_tracks_existing_batch(client, location):
    data = payload(client, location)
    batch = client.post('/api/batches', json={'id': uid(), 'photos': data['photos'], 'location_id': location,
        'note': '  原样保留\n', 'photo_notes': {data['photos'][0]: '特写'}}, headers=H).json
    args = dict(id=uid(), operation_id=uid(), photos=data['photos'], location_id=location,
                reason='收集照片', note='  原样保留\n', photo_notes={data['photos'][0]: '特写'})
    result = client.post('/api/agent/batches', json=args, headers=H)
    assert result.status_code == 200 and result.json['id'] == batch['id']
    assert client.post('/api/agent/batches', json=args, headers=H).json == result.json
    receipt = client.get('/api/agent/operations/' + args['operation_id']).json
    assert receipt == {'kind': 'agent_collect', 'result': result.json}
    assert client.post('/api/agent/batches', json={**args, 'note': '不同请求'}, headers=H).status_code == 409
    assert len(client.get('/api/batches').json) == 1


def test_agent_collect_rolls_back_batch_if_receipt_fails(app, client, location):
    data = payload(client, location)
    args = dict(id=uid(), operation_id=uid(), photos=data['photos'], location_id=location, reason='收集照片')
    with app.app_context():
        app.db().execute("CREATE TRIGGER reject_receipt BEFORE INSERT ON operations BEGIN SELECT RAISE(ABORT, 'test receipt failure'); END")
        app.db().commit()
    assert client.post('/api/agent/batches', json=args, headers=H).status_code == 409
    assert client.get('/api/batches').json == []


def test_recognition_shared_enqueue_wakes_and_keeps_transaction(monkeypatch, tmp_path):
    import threading
    from unittest.mock import Mock
    from app import create_app
    events = []
    real_event = threading.Event
    def event():
        value = real_event()
        value.set = Mock(wraps=value.set)
        events.append(value)
        return value
    monkeypatch.setattr('inventory.jobs.runner.threading.Event', event)
    application = create_app(tmp_path / 'data', testing=True)
    browser = application.test_client()
    with browser.session_transaction() as session:
        session['authenticated'] = True
    loc = uid()
    browser.post('/api/locations', json={'id': loc, 'name': '测试', 'code': 'TEST'}, headers=H)
    data = {**payload(browser, loc), 'identity': 'confirmed'}
    browser.post('/api/items', json=data, headers=H)
    for value in events:
        value.set.reset_mock()
    args = {'operation_id': uid(), 'reason': '识别'}
    assert browser.post(f"/api/agent/items/{data['id']}/recognition", json=args, headers=H).status_code == 202
    assert sum(value.set.call_count for value in events) == 1
    # The helper does not commit the caller's transaction.
    with application.app_context():
        conn = application.db()
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('UPDATE items SET version=version+1 WHERE id=?', (data['id'],))
        job = application.enqueue_recognition_in_transaction(conn, data['id'])
        conn.rollback()
        assert not conn.execute('SELECT 1 FROM recognition_jobs WHERE id=?', (job['id'],)).fetchone()
    for value in events:
        value.set.reset_mock()
    legacy = {**data, 'id': uid(), 'operation_id': uid()}
    browser.post('/api/items', json=legacy, headers=H)
    # Item creation also wakes the independent showcase queue; measure this enqueue only.
    for value in events:
        value.set.reset_mock()
    assert browser.post(f"/api/items/{legacy['id']}/recognition", headers=H).status_code == 202
    assert sum(value.set.call_count for value in events) == 1


def test_missing_recognition_item_has_chinese_error(client):
    for path in [f'/api/items/{uid()}/recognition', f'/api/agent/items/{uid()}/recognition']:
        response = client.post(path, json={'operation_id': uid(), 'reason': '识别'}, headers=H)
        assert response.status_code == 404
        assert response.json['error'] == '物品不存在'


def test_agent_collect_note_conflicts_preserve_data_and_have_no_receipt(client, location):
    data = payload(client, location)
    original = dict(id=uid(), photos=data['photos'], location_id=location, note='原说明',
                    photo_notes={data['photos'][0]: '正面'})
    batch = client.post('/api/batches', json=original, headers=H).json
    another_location = uid()
    client.post('/api/locations', json={'id': another_location, 'name': '另一个位置', 'code': 'OTHER'}, headers=H)
    for changes in [{'note': '新说明'}, {'id': uid(), 'note': '新说明'},
                    {'photo_notes': {data['photos'][0]: '不同说明'}}, {'location_id': another_location}]:
        args = {**original, **changes, 'operation_id': uid(), 'reason': '收集'}
        response = client.post('/api/agent/batches', json=args, headers=H)
        assert response.status_code == 409
        assert response.json['code'] == 'batch_notes_conflict'
        assert response.json['batch_id'] == batch['id']
        assert client.get('/api/agent/operations/' + args['operation_id']).status_code == 404
        assert client.get('/api/batches').json == [batch]


def test_agent_collect_uses_same_note_validation(client, location):
    data = payload(client, location)
    photo = data['photos'][0]
    for invalid, message in [({'note': None}, '整批说明'), ({'note': '字' * 1001}, '整批说明'),
                             ({'photo_notes': {photo: 3}}, '单张说明'),
                             ({'photo_notes': {'outside': '说明'}}, '单张说明'),
                             ({'photo_notes': {photo: '字' * 1001}}, '单张说明')]:
        args = dict(id=uid(), operation_id=uid(), photos=[photo], location_id=location, reason='收集', **invalid)
        response = client.post('/api/agent/batches', json=args, headers=H)
        assert response.status_code == 400 and message in response.json['error']
        assert client.get('/api/agent/operations/' + args['operation_id']).status_code == 404
    assert client.get('/api/batches').json == []
