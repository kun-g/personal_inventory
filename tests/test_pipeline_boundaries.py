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
    monkeypatch.setattr('inventory_mcp.photo_arguments', lambda *args: [{'sha256': 'ignored'}])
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
