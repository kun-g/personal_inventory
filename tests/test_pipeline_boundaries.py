"""Regressions for assessment §13: shared candidate checks and HTTP photo guard."""
import asyncio
import base64
import io
import json
from unittest.mock import Mock
import uuid

import httpx
from PIL import Image
import pytest

from app import create_app
from inventory_mcp import InventoryClient, create_server

H = {'X-Inventory-Client': 'web'}


def uid():
    return str(uuid.uuid4())


def photo_bytes():
    output = io.BytesIO()
    Image.new('RGB', (20, 20), 'green').save(output, 'PNG')
    return output.getvalue()


@pytest.fixture
def http_app(tmp_path):
    app = create_app(tmp_path / 'data', password='test', testing=True)
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test')
    client = app.test_client()
    client.post('/api/login', json={'password': 'test'}, headers=H)
    location = uid()
    client.post('/api/locations', json={'id': location, 'name': '位置', 'code': 'TEST'}, headers=H)
    photo = client.post('/api/photos', data={'photo': (io.BytesIO(photo_bytes()), 'p.png')}, headers=H).json['id']
    return app, client, location, photo


@pytest.mark.parametrize('actor', ['web', 'agent'])
def test_every_candidate_commit_rejects_used_id_atomically(http_app, actor):
    app, client, location, photo = http_app
    existing = client.post('/api/items', json={'id': uid(), 'operation_id': uid(), 'name': '已有物品',
                            'location_id': location, 'photos': [photo], 'identity': 'confirmed'}, headers=H).json
    batch = client.post('/api/batches', json={'id': uid(), 'location_id': location, 'photos': [photo],
                                             'source_item_id': existing['id']}, headers=H).json
    batch = client.post(f'/api/batches/{batch["id"]}/manual', headers=H).json
    # A malformed/old persisted candidate can collide with the inventory namespace.
    row = {**batch['candidates'][0], 'id': existing['id'], 'selected': True}
    with app.app_context():
        with app.db() as conn:
            conn.execute('UPDATE batches SET candidates=? WHERE id=?', (json.dumps([row]), batch['id']))
        receipts = app.db().execute('SELECT COUNT(*) FROM operations').fetchone()[0]
        histories = app.db().execute('SELECT COUNT(*) FROM history').fetchone()[0]
    body = {'operation_id': uid(), 'version': batch['version']}
    route = f'/api/batches/{batch["id"]}/commit'
    if actor == 'agent':
        body.update(candidate_ids=[row['id']], reason='核对入库')
        route = '/api/agent' + route[len('/api'):]
    else:
        body['candidates'] = [row]
    result = client.post(route, json=body, headers=H)
    assert result.status_code == 409 and result.json['error'] == '候选编号已使用'
    assert client.get(f'/api/batches/{batch["id"]}').json['version'] == batch['version']
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM items').fetchone()[0] == 1
        assert app.db().execute('SELECT COUNT(*) FROM operations').fetchone()[0] == receipts
        assert app.db().execute('SELECT COUNT(*) FROM history').fetchone()[0] == histories


@pytest.mark.parametrize('tool', ['create_item', 'collect_photos', 'submit_showcase_candidate'])
@pytest.mark.parametrize('source', ['path', 'photo_id'])
def test_tool_guard_rejects_http_sources_before_body_or_existing_receipt(http_app, monkeypatch, tmp_path, tool, source):
    app, _, location, photo = http_app
    client = InventoryClient('http://inventory.test', app.config['DATA_DIR'],
                             httpx.WSGITransport(app), checkout=tmp_path, http_mode=True)
    local = tmp_path / 'private.png'
    local.write_bytes(photo_bytes())
    monkeypatch.delenv('INVENTORY_PHOTO_DIRS', raising=False)
    forbidden = {'path': str(local)} if source == 'path' else {'photo_id': photo}
    receipt = Mock(return_value={'operation_id': uid(), 'replayed': True, 'result': {}})
    monkeypatch.setattr(client, 'receipt', receipt)
    opened = Mock(side_effect=AssertionError('must not open a disallowed source'))
    monkeypatch.setattr('inventory_mcp.os.open', opened)
    # Model a future tool forgetting its per-helper mode flag: bypass fingerprints.
    # The shared registration guard must still stop it before it can see a receipt.
    monkeypatch.setattr('inventory_mcp.prepare_photos', lambda *args: [])
    arguments = {'photos': [forbidden], 'location_id': location}
    if tool == 'create_item':
        arguments['reason'] = '登记'
    elif tool == 'submit_showcase_candidate':
        arguments = {'photo': forbidden, 'item_id': uid(), 'kind': 'generated', 'reason': '候选',
                     'generation_requested_by_user': True}
    async def run():
        return await create_server(client).call_tool(tool, arguments)
    try:
        with pytest.raises(Exception, match='HTTP'):
            asyncio.run(run())
    finally:
        client.close()
    receipt.assert_not_called()
    opened.assert_not_called()


def test_batch_receipt_ignores_unaccepted_candidate_metadata(http_app):
    app, client, location, photo = http_app
    batch = client.post('/api/batches', json={'id': uid(), 'location_id': location, 'photos': [photo]}, headers=H).json
    batch = client.post(f'/api/batches/{batch["id"]}/manual', headers=H).json
    row = {**batch['candidates'][0], 'selected': True}
    body = {'operation_id': uid(), 'version': batch['version'], 'candidates': [row]}
    route = f'/api/batches/{batch["id"]}/commit'
    first = client.post(route, json=body, headers=H)
    assert first.status_code == 200
    row['client_debug_note'] = 'ignored by the candidate command'
    repeated = client.post(route, json=body, headers=H)
    assert repeated.json == first.json and repeated.headers['X-Inventory-Replayed'] == 'true'


@pytest.mark.parametrize('prefix,claimed,actor', [('/api', None, 'web'), ('/api', 'web', 'web'),
    ('/api', 'mcp', 'mcp'), ('/api/agent', 'web', 'mcp'), ('/api/agent', 'mcp', 'mcp')])
def test_http_actor_comes_from_header_and_legacy_forwarding(http_app, prefix, claimed, actor):
    app, client, location, photo = http_app
    headers = {**H, **({'X-Inventory-Actor': claimed} if claimed else {})}
    body = {'id': uid(), 'operation_id': uid(), 'location_id': location, 'photos': [photo],
            'identity': 'confirmed', 'reason': '[agent] 客户端自报'}
    created = client.post(prefix + '/items', json=body, headers=headers)
    assert created.status_code == 201
    edited = client.put(prefix + '/items/' + body['id'], headers=headers,
                        json={**created.json, 'operation_id': uid(), 'reason': '[agent] 更改', 'name': '新名称'})
    assert edited.status_code == 200
    history = client.get('/api/items/' + body['id'] + '/history').json
    assert {entry['actor'] for entry in history} == {actor}
    reverted = client.post(prefix + '/items/' + body['id'] + '/revert', headers=headers,
                           json={'operation_id': uid(), 'version': 2, 'reason': '撤销', 'history_id': history[1]['id']})
    assert reverted.status_code == (400 if actor == 'web' else 200)
    with app.app_context():
        receipts = app.db().execute('SELECT actor FROM operations WHERE item_id=?', (body['id'],)).fetchall()
        assert {row['actor'] for row in receipts} == {actor}


def test_agent_route_prefix_requires_login_and_same_origin(http_app):
    app, _, _, _ = http_app
    client = app.test_client()
    headers = {**H, 'X-Inventory-Actor': 'mcp'}
    # Old clients still use these aliases without an actor header.
    for method, path in [('POST', '/api/agent/items'), ('PUT', '/api/agent/items/' + uid()),
                         ('POST', '/api/agent/locations'), ('PUT', '/api/agent/locations/' + uid()),
                         ('PUT', '/api/agent/items/' + uid() + '/showcase')]:
        assert client.open(path, method=method, json={}, headers=headers).status_code == 401
    client.post('/api/login', json={'password': 'test'}, headers=H)
    assert client.post('/api/agent/locations', json={}, headers={**headers, 'Origin': 'https://foreign.test'}).status_code == 403


def test_unnumbered_draft_saves_and_recognition_leave_receipt_count_unchanged(http_app):
    app, client, location, photo = http_app
    batch = client.post('/api/batches', json={'id': uid(), 'location_id': location, 'photos': [photo]}, headers=H).json
    batch = client.post(f'/api/batches/{batch["id"]}/manual', headers=H).json
    for _ in range(3):
        result = client.put(f'/api/batches/{batch["id"]}', json={'version': batch['version'], 'candidates': batch['candidates']}, headers=H)
        assert result.status_code == 200
        batch = result.json
    item = client.post('/api/items', json={'id': uid(), 'operation_id': uid(), 'location_id': location,
                                          'photos': [photo], 'identity': 'confirmed'}, headers=H).json
    for _ in range(3):
        assert client.post(f'/api/items/{item["id"]}/recognition', headers=H).status_code == 202
    with app.app_context():
        assert app.db().execute('SELECT kind FROM operations').fetchall()[0]['kind'] == 'create'
        assert app.db().execute('SELECT COUNT(*) FROM operations').fetchone()[0] == 1


def test_recognition_receipt_replay_returns_completed_request_status(http_app):
    _, client, location, photo = http_app
    item = client.post('/api/items', json={'id': uid(), 'operation_id': uid(), 'location_id': location,
                                          'photos': [photo], 'identity': 'confirmed'}, headers=H).json
    route = f'/api/agent/items/{item["id"]}/recognition'
    body = {'operation_id': uid(), 'reason': '识别'}
    first = client.post(route, json=body, headers=H)
    replay = client.post(route, json=body, headers=H)
    assert first.status_code == 202 and replay.status_code == 200
    assert replay.json == first.json and replay.headers['X-Inventory-Replayed'] == 'true'


@pytest.mark.parametrize('prefix,claimed,actor', [('/api', None, 'web'), ('/api', 'web', 'web'),
    ('/api', 'mcp', 'mcp'), ('/api/agent', 'web', 'mcp'), ('/api/agent', 'mcp', 'mcp')])
def test_location_and_showcase_use_header_or_legacy_actor(http_app, prefix, claimed, actor):
    app, client, location, photo = http_app
    headers = {**H, **({'X-Inventory-Actor': claimed} if claimed else {})}
    changed = client.put(prefix + '/locations/' + location, json={'operation_id': uid(), 'version': 1,
                                                                 'name': '改位置', 'reason': '核对'}, headers=headers)
    assert changed.status_code == 200
    item = client.post('/api/items', json={'id': uid(), 'operation_id': uid(), 'location_id': location,
                                          'photos': [photo], 'identity': 'confirmed'}, headers=H).json
    selected = client.put(prefix + '/items/' + item['id'] + '/showcase', headers=headers,
                          json={'operation_id': uid(), 'version': 1, 'kind': 'original',
                                'photo_id': photo, 'confirmed_by_user': True, 'reason': '核对'})
    assert selected.status_code == 200
    with app.app_context():
        assert app.db().execute('SELECT actor FROM location_history WHERE location_id=?', (location,)).fetchone()['actor'] == actor
        assert app.db().execute('SELECT actor FROM showcase_history WHERE item_id=?', (item['id'],)).fetchone()['actor'] == actor


def test_impossible_batch_retry_does_not_tell_client_to_wait(http_app):
    _, client, location, photo = http_app
    batch = client.post('/api/batches', json={'id': uid(), 'location_id': location, 'photos': [photo]}, headers=H).json
    client.post(f'/api/batches/{batch["id"]}/manual', headers=H)
    retry = client.post(f'/api/batches/{batch["id"]}/retry', headers=H)
    assert retry.status_code == 409
    assert retry.json == {'code': 'invalid_state', 'error': '这批照片已有整理结果', 'retry': 'never', 'details': {}}


def test_every_inventory_write_route_has_one_agent_entry(http_app):
    import re
    app, _, _, _ = http_app
    writes = {'POST', 'PUT', 'PATCH', 'DELETE'}
    def shape(rule):
        return re.sub(r'<([^<>:]+:)?[^<>]+>', lambda m: '<' + (m[1] or '') + '>', rule)
    routes = list(app.url_map.iter_rules())
    for route in routes:
        if (not route.rule.startswith('/api/') or route.rule.startswith('/api/agent/')
                or route.rule in {'/api/login', '/api/logout'}):
            continue
        agent = '/api/agent/' + route.rule[len('/api/'):]
        for method in route.methods & writes:
            matches = [r for r in routes if shape(r.rule) == shape(agent) and method in r.methods]
            assert len(matches) == 1, (route.rule, method, matches)
            # Every legacy route now forwards to the same canonical handler,
            # including the four commands with actor-specific payload shapes.
            assert app.view_functions[matches[0].endpoint].__wrapped__ is app.view_functions[route.endpoint]


def test_mcp_reorganize_feedback_receipt_is_labelled_mcp(http_app):
    app, browser, location, photo = http_app
    batch = browser.post('/api/batches', json={'id': uid(), 'location_id': location, 'photos': [photo]}, headers=H).json
    batch = browser.post(f'/api/batches/{batch["id"]}/manual', headers=H).json
    client = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))
    async def run():
        return await create_server(client).call_tool('request_reorganize', {
            'batch_id': batch['id'], 'candidate_ids': [batch['candidates'][0]['id']],
            'opinion': '重新核对型号', 'request_key': 'feedback-actor'})
    try:
        asyncio.run(run())
    finally:
        client.close()
    with app.app_context():
        assert app.db().execute("SELECT actor FROM operations WHERE kind='batch.feedback'").fetchone()['actor'] == 'mcp'


def test_video_push_uses_agent_commands_for_every_batch_write(http_app, tmp_path, monkeypatch):
    from scripts.video_intake import push
    import batches
    app, _, _, photo = http_app
    video = tmp_path / 'example.mp4'
    video.write_bytes(b'test video namespace')
    output = tmp_path / 'video-output'
    output.mkdir()
    (output / 'segments.json').write_text(json.dumps([
        {'id': 'seg1', 'start': 0, 'end': 1, 'location_said': '', 'narration': []}]))
    (output / 'candidates.json').write_text(json.dumps([
        {'segment': 'seg1', 'name': '电阻', 'frame_files': ['fake-frame.jpg'], 'frame_times': [0]}]))
    monkeypatch.setattr('sys.argv', ['push.py', str(video), str(output)])
    monkeypatch.setattr(push, 'configuration', lambda _: ('http://inventory.test', app.config['DATA_DIR']))
    def client_factory(url, data):
        client = InventoryClient(url, data, httpx.WSGITransport(app))
        # Frame extraction/upload is outside this routing test; use a real stored photo.
        client.upload = lambda _: photo
        return client
    monkeypatch.setattr(push, 'InventoryClient', client_factory)
    observed = []
    original = batches.apply
    def observe(ctx, command):
        observed.append((command.kind, ctx.actor))
        return original(ctx, command)
    monkeypatch.setattr(batches, 'apply', observe)
    push.main()
    push.main()  # Stable agent collection receipt; draft saves still see the current version.
    assert observed == [('agent_collect', 'mcp'), ('batch.manual', 'mcp'), ('batch.save', 'mcp')] * 2
    with app.app_context():
        assert app.db().execute("SELECT actor FROM operations WHERE kind='agent_collect'").fetchone()['actor'] == 'mcp'
        assert app.db().execute('SELECT COUNT(*) FROM batches').fetchone()[0] == 1
        assert app.db().execute('SELECT COUNT(*) FROM items').fetchone()[0] == 0


@pytest.mark.parametrize('prefix,actor', [('/api', 'web'), ('/api/agent', 'mcp')])
def test_revert_reason_prefix_follows_actor(http_app, prefix, actor):
    _, client, location, photo = http_app
    item = client.post('/api/items', json={'id': uid(), 'operation_id': uid(), 'location_id': location,
                                          'photos': [photo], 'identity': 'confirmed'}, headers=H).json
    changed = client.put('/api/items/' + item['id'], headers=H,
                         json={**item, 'operation_id': uid(), 'reason': '改名', 'name': '新名'}).json
    history = client.get('/api/items/' + item['id'] + '/history').json[0]
    response = client.post(prefix + '/items/' + item['id'] + '/revert', headers=H,
                           json={'operation_id': uid(), 'version': changed['version'],
                                 'history_id': history['id'], 'reason': '还原'})
    assert response.status_code == 200
    newest = client.get('/api/items/' + item['id'] + '/history').json[0]
    assert newest['actor'] == actor
    expected = ('[agent] ' if actor == 'mcp' else '') + f'还原 (revert #{history["id"]})'
    assert newest['reason'] == expected
