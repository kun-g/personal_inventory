"""Additive API contracts, audit snapshots, concurrency and legacy compatibility."""
import json
from concurrent.futures import ThreadPoolExecutor

from test_app import H, app, client, location, payload, uid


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
    assert len(history) == 3 and history[0]['reason'].startswith('[agent] ')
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
    app.config['GROUP_RECOGNIZER'] = lambda paths: [dict(name='元件', photo_indices=[1])]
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
    app.config['GROUP_RECOGNIZER'] = lambda paths: [dict(name='A', photo_indices=[1]), dict(name='B', photo_indices=[1])]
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


def test_agent_recognition_receipt(app, client, location):
    data = {**payload(client, location), 'identity': 'confirmed'}
    client.post('/api/items', json=data, headers=H)
    args = {'operation_id': uid(), 'reason': '[agent] 识别'}
    path = f"/api/agent/items/{data['id']}/recognition"
    result = client.post(path, json=args, headers=H)
    assert result.status_code == 202
    app.config['RECOGNIZER'] = lambda paths: {'name': '测试器件'}
    assert app.run_recognition_job()
    assert client.post(path, json=args, headers=H).json == result.json
    assert client.post(path, json={**args, 'reason': '另一个操作'}, headers=H).status_code == 409
    assert client.post(path, json={**args, 'operation_id': uid()}, headers=H).json['id'] == result.json['id']
    with app.app_context():
        assert app.db().execute('SELECT count(*) FROM recognition_jobs').fetchone()[0] == 1
