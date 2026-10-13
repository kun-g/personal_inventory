"""MCP actor provenance, old-client forwarding and cross-URL receipt recovery."""
import copy
import json

import anyio
import httpx
import pytest

from inventory_mcp import InventoryClient, create_server
from operation_http import actor
from test_app import H, app, client, location, payload, photo, uid
from test_attributes import board, document, fact

MCP = {**H, 'X-Inventory-Actor': 'mcp'}
MCP_VARIANTS = ['MCP', ' mcp', ' \tMcP\t ']
# Header and alias are the two ways to become mcp. Every alias spelling pins the
# same actor and header spellings normalize (first test), so one of each suffices.
ENTRYPOINTS = [
    ('/api', MCP),
    ('/api/agent', H),
]


def test_actor_is_header_or_forwarding_context_not_path(app):
    with app.app_context():
        assert actor() == 'worker'
    for path in ('/api/items', '/api/agent/not-a-registered-alias'):
        values = [(None, 'web'), ('mcp', 'mcp'), *[(value, 'mcp') for value in MCP_VARIANTS],
                  ('', 'web'), (' WEB ', 'web'), ('cli', 'web'), (' WORKER ', 'web'), ('unknown', 'web')]
        for value, expected in values:
            headers = H if value is None else {**H, 'X-Inventory-Actor': value}
            with app.test_request_context(path, headers=headers):
                assert actor() == expected


@pytest.mark.parametrize('prefix,headers', ENTRYPOINTS)
@pytest.mark.parametrize('source,confidence', [('user', 'confirmed'), ('datasheet', 'confirmed')])
def test_mcp_confirmation_rules_cover_all_entrypoints(client, location, prefix, headers, source, confidence):
    item = board(client, location)
    data = {'operation_id': uid(), 'version': 0, 'reason': '核对参数',
            'document': document(parameters={'logic_level': fact('3.3V', source, confidence, '规格')})}
    result = client.put(f'{prefix}/items/{item["id"]}/attributes', json=data, headers=headers)
    assert result.status_code == 400 and result.json['code'] == 'invalid'
    assert '不能把属性标成用户已确认' in result.json['error']
    assert client.get('/api/operations/' + data['operation_id']).status_code == 404
    # The unmodified browser marker keeps browser rules and does not become MCP.
    result = client.put(f'/api/items/{item["id"]}/attributes', json=data, headers=H)
    assert result.status_code == 200
    assert client.get(f'/api/items/{item["id"]}/attributes').json['history'][0]['reason'] == '核对参数'
    # Keeping a stored confirmed fact is allowed, changing one is still rejected.
    data.update(version=1, operation_id=uid())
    assert client.put(f'{prefix}/items/{item["id"]}/attributes', json=data, headers=headers).status_code == 200
    changed = copy.deepcopy(data)
    changed.update(version=2, operation_id=uid())
    changed['document']['parameters']['logic_level']['value'] = '5V'
    assert client.put(f'{prefix}/items/{item["id"]}/attributes', json=changed, headers=headers).status_code == 400


def test_normalized_actor_keeps_mcp_command_history_and_receipt(client, location):
    # Normalization is checked per spelling above; history and receipts follow the actor.
    headers = {**H, 'X-Inventory-Actor': MCP_VARIANTS[-1]}
    data = payload(client, location)
    assert client.post('/api/items', json=data, headers=headers).status_code == 400
    data['reason'] = '核对新建'
    first = client.post('/api/items', json=data, headers=headers)
    assert first.status_code == 201
    history = client.get(f'/api/items/{data["id"]}/history').json
    assert history[0]['actor'] == 'mcp' and history[0]['reason'] == '[agent] 核对新建'
    replay = client.post('/api/items', json=data, headers=MCP)
    assert replay.json == first.json and replay.headers['X-Inventory-Replayed'] == 'true'


@pytest.mark.parametrize('prefix,headers', ENTRYPOINTS)
def test_masking_in_mcp_write_read_history_and_replay(client, location, prefix, headers):
    item = board(client, location, name='手机', model='Pixel', category='数码设备/手机与平板')
    secret = 'SERIAL-PRIVATE-1234'
    data = {'operation_id': uid(), 'version': 0, 'reason': '记录实拍', 'document': {
        'capabilities': [], 'parameters': {'serial_number': fact(secret, 'photo', 'inferred', secret)}}}
    path = f'{prefix}/items/{item["id"]}/attributes'
    written = client.put(path, json=data, headers=headers)
    assert written.status_code == 200
    assert secret not in written.get_data(as_text=True)
    replay = client.put(path, json=data, headers=headers)
    assert replay.json == written.json and replay.headers['X-Inventory-Replayed'] == 'true'
    for read_path in (f'/api/items/{item["id"]}/attributes', '/api/operations/' + data['operation_id'],
                      '/api/agent/operations/' + data['operation_id']):
        response = client.get(read_path, headers=MCP)
        assert response.status_code == 200 and secret not in response.get_data(as_text=True)
    # Explicit reveal is the existing opt-in behavior for either actor.
    revealed = client.get(f'/api/items/{item["id"]}/attributes?reveal=1', headers=MCP)
    assert revealed.json['document']['parameters']['serial_number']['value'] == secret


@pytest.mark.parametrize('first_legacy', [True, False])
def test_mcp_receipts_survive_switching_between_alias_and_canonical(app, client, location, first_legacy):
    first_prefix, second_prefix = ('/api/agent', '/api') if first_legacy else ('/api', '/api/agent')
    first_headers, second_headers = (H, MCP) if first_legacy else (MCP, H)

    def write(suffix, data, first_status, replay_status=None):
        first = client.post(first_prefix + suffix, json=data, headers=first_headers)
        assert first.status_code == first_status, first.json
        replay = client.post(second_prefix + suffix, json=data, headers=second_headers)
        assert replay.status_code == (replay_status or first_status), replay.json
        assert replay.json == first.json and replay.headers['X-Inventory-Replayed'] == 'true'
        receipt = client.get('/api/operations/' + data['operation_id'], headers=MCP).json
        assert receipt['result'] == first.json
        return first.json

    item = write('/items', {**payload(client, location), 'reason': '核对新建'}, 201)
    assert client.get(f'/api/items/{item["id"]}/history').json[0]['actor'] == 'mcp'
    write(f'/items/{item["id"]}/recognition', {'operation_id': uid(), 'reason': '核对照片'}, 202, 200)
    batch = write('/batches', {'id': uid(), 'operation_id': uid(), 'location_id': location,
                              'photos': [photo(client)[0]], 'reason': '收集照片'}, 201, 200)
    batch = client.post(f'/api/batches/{batch["id"]}/manual', headers=H).json
    candidate_id = batch['candidates'][0]['id']
    write(f'/batches/{batch["id"]}/commit', {'operation_id': uid(), 'version': batch['version'],
          'candidate_ids': [candidate_id], 'separate_candidate_ids': [candidate_id], 'reason': '核对候选'}, 200)
    assert client.get(f'/api/items/{candidate_id}/history').json[0]['actor'] == 'mcp'


@pytest.mark.parametrize('http_mode', [False, True])
def test_mcp_client_pins_actor_for_every_request_and_cannot_override_it(app, client, location, http_mode):
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    item = board(client, location)
    requests = []
    backend = httpx.WSGITransport(app)

    def handle(request):
        requests.append(request)
        assert '/api/agent/' not in request.url.path
        assert request.headers['X-Inventory-Client'] == 'web'
        assert request.headers['X-Inventory-Actor'] == 'mcp'
        return backend.handle_request(request)

    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'],
                                httpx.MockTransport(handle), http_mode=http_mode)
    try:
        result = inventory.request('PUT', f'/api/items/{item["id"]}/attributes', headers={
            'x-inventory-actor': 'web'}, json={'operation_id': uid(), 'version': 0, 'reason': '核对参数',
            'document': document(parameters={'logic_level': fact('3.3V', 'user', 'confirmed', '')})})
        assert result.status_code == 400
        server = create_server(inventory)
        async def call():
            return await server.call_tool('set_item_attributes', {'item_id': item['id'],
                'document': document(), 'reason': '记录规格', 'request_key': 'record'})
        response = anyio.run(call)
        assert json.loads(response[0].text)['result']['version'] == 1
        # Expired session reauthentication and retry also keep the MCP identity.
        inventory.http.cookies.clear()
        assert inventory.json('GET', '/api/locations')
        assert sum(r.url.path == '/api/login' for r in requests) == 2
        assert any(r.url.path.startswith('/api/operations/') for r in requests)
    finally:
        inventory.close()


def test_http_actor_is_an_audit_label_not_an_authorization_boundary(client, location):
    """Document the existing shared-session limitation, as required by ADR-0002."""
    item = board(client, location)
    data = {'operation_id': uid(), 'version': 0, 'reason': '用户核对',
            'document': document(parameters={'logic_level': fact('3.3V', 'user', 'confirmed', '')})}
    path = f'/api/items/{item["id"]}/attributes'
    assert client.put(path, json=data, headers=MCP).status_code == 400
    # A raw authenticated HTTP caller can omit/change its self-declared actor.
    # On main the equivalent bypass was choosing this path instead of /agent/.
    assert client.put(path, json=data, headers={**H, 'X-Inventory-Actor': 'web'}).status_code == 200


@pytest.mark.parametrize('prefix,headers', ENTRYPOINTS)
def test_alias_and_actor_do_not_bypass_session_or_origin(app, prefix, headers):
    anonymous = app.test_client()
    response = anonymous.post(prefix + '/items', json={}, headers=headers)
    assert response.status_code == 401
    response = anonymous.post(prefix + '/items', json={}, headers={**headers, 'Origin': 'https://evil.test'})
    assert response.status_code == 403


@pytest.mark.parametrize('prefix,headers', ENTRYPOINTS)
@pytest.mark.parametrize('suffix', ['/items', '/batches', '/batches/{id}/commit', '/items/{id}/recognition'])
# get_json gives None for null, broken JSON and non-JSON bodies alike; [] is the
# parsed non-object case.
@pytest.mark.parametrize('data,content_type', [('[]', 'application/json'), ('broken', 'application/json')])
def test_mcp_commands_preserve_strict_json_object_errors(client, prefix, headers, suffix, data, content_type):
    response = client.post(prefix + suffix.format(id=uid()), data=data, content_type=content_type, headers=headers)
    assert response.status_code == 400
    assert response.json['code'] == 'invalid' and response.json['error'] == '需要 JSON 对象'
