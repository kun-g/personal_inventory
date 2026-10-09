"""Formal F7 acceptance: exact stock conservation, boundaries, rollback and read contracts."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sqlite3
import threading

import anyio
import httpx
import pytest

from inventory_mcp import InventoryClient, create_server
from test_app import H, app, client, location, uid
from test_reservations import make_item, create_project, move, current_item, current_project


def availability(client, item):
    response = client.get(f"/api/items/{item['id']}")
    assert response.status_code == 200
    return response.json['availability']


def transfer(client, item, location, quantity, **extra):
    return client.post(f"/api/items/{item['id']}/move", headers=H, json=dict(
        version=item['version'], operation_id=uid(), reason='部分移到另一个盒子',
        location_id=location, quantity=quantity, **extra))


def test_partial_move_reserve_checkout_return_consume_conserve_across_locations(client, location):
    dest = client.post('/api/locations', headers=H, json=dict(id=uid(), code='B99', name='另一个盒子')).json
    first = make_item(client, location, quantity=5)
    separate = make_item(client, dest['id'], quantity=2)
    # Same model in another unit is not part of this aggregate.
    make_item(client, dest['id'], quantity=100, unit='袋')
    project = create_project(client)
    reserved = move(client, project, 'reserve', first, 2)
    assert reserved.status_code == 200
    operation_id = uid()
    body = dict(version=first['version'], operation_id=operation_id, reason='移动未预留的部分',
                location_id=dest['id'], quantity=2)
    moved = client.post(f"/api/items/{first['id']}/move", headers=H, json=body)
    assert moved.status_code == 200, moved.json
    target = moved.json['target']
    assert target['location_id'] == dest['id'] and target['id'] != separate['id']
    assert target['photos'] == first['photos'] and target['model'] == first['model']
    assert (moved.json['source']['quantity'], target['quantity']) == (3, 2)
    assert moved.json['source_availability']['reserved'] == 2
    assert moved.json['source_availability']['same_model_available'] == 5
    replayed = client.post(f"/api/items/{first['id']}/move", headers=H, json=body)
    assert replayed.json == moved.json and replayed.headers['X-Inventory-Replayed'] == 'true'
    first = current_item(client, first)
    project = current_project(client, project)
    held = move(client, project, 'checkout', first, 2, disposition='hold')
    assert held.status_code == 200, held.json
    assert (held.json['availability']['on_hand'], held.json['availability']['reserved'],
            held.json['availability']['held'], held.json['availability']['same_model_available']) == (1, 0, 2, 5)
    project = held.json['project']
    first = current_item(client, first)
    returned = move(client, project, 'return', first, 1)
    assert returned.json['availability']['held'] == 1
    consumed = move(client, returned.json['project'], 'consume', current_item(client, first), 1)
    assert consumed.status_code == 200
    view = consumed.json['availability']
    assert (view['on_hand'], view['held'], view['consumed'], view['same_model_available']) == (2, 0, 1, 6)
    assert current_item(client, separate)['quantity'] == 2
    assert current_item(client, target)['quantity'] == 2
    detail = client.get(f"/api/projects/{project['id']}").json
    assert detail['commitments'][0]['bucket'] == 'consumed'
    assert detail['items'][0]['projects'][0]['project_id'] == project['id']


@pytest.mark.parametrize('action,quantity,disposition', [
    ('reserve', 1, None), ('release', 1, None), ('checkout', 1, 'hold'),
    ('return', 1, None), ('consume', 1, None), ('intend', None, None), ('clear_intent', None, None)])
def test_every_stock_action_replays_original_snapshot_without_changes(client, location, action, quantity, disposition):
    item = make_item(client, location, quantity=4)
    project = create_project(client)
    for pre_action, amount, mode in [('reserve', 2, None), ('checkout', 1, 'hold'), ('intend', None, None)]:
        if action == 'intend' and pre_action == 'intend':
            continue
        result = move(client, current_project(client, project), pre_action, current_item(client, item), amount, disposition=mode)
        assert result.status_code == 200
    item, project = current_item(client, item), current_project(client, project)
    op = uid()
    first = move(client, project, action, item, quantity, disposition=disposition, operation_id=op)
    assert first.status_code == 200, first.json
    before_history = client.get(f"/api/items/{item['id']}/history").json
    again = move(client, project, action, item, quantity, disposition=disposition, operation_id=op)
    assert again.json == first.json and again.headers['X-Inventory-Replayed'] == 'true'
    assert client.get(f"/api/items/{item['id']}/history").json == before_history
    assert current_project(client, project)['version'] == first.json['project']['version']


@pytest.mark.parametrize('precision,quantity', [('estimate', 10), ('unknown', None)])
@pytest.mark.parametrize('action', ['reserve', 'checkout', 'return', 'consume'])
def test_uncertain_stock_only_accepts_intent(client, location, precision, quantity, action):
    item = make_item(client, location, precision=precision, quantity=quantity)
    project = create_project(client)
    response = move(client, project, action, item, 1, disposition='hold')
    assert response.status_code == 409 and response.json['code'] == 'quantity_unconfirmed'
    assert current_item(client, item)['quantity'] == quantity
    assert current_project(client, project)['version'] == project['version']
    assert move(client, project, 'intend', item).status_code == 200
    assert availability(client, item)['available'] is None


@pytest.mark.parametrize('quantity', [0, -1, True, None, 'bad', 1e10, float('nan'), float('inf')])
def test_invalid_amount_does_not_leave_receipt(client, app, location, quantity):
    item, project, op = make_item(client, location), create_project(client), uid()
    result = move(client, project, 'reserve', item, quantity, operation_id=op)
    assert result.status_code == 400
    with app.app_context():
        assert app.db().execute('SELECT 1 FROM operations WHERE id=?', (op,)).fetchone() is None


@pytest.mark.parametrize('quantity,part', [(0.3, 0.1), (0.0000003, 0.0000001)])
def test_fractional_quantities_are_not_rounded_or_lost(client, location, quantity, part):
    item, project = make_item(client, location, quantity=quantity), create_project(client)
    reserved = move(client, project, 'reserve', item, part)
    held = move(client, reserved.json['project'], 'checkout', item, part, disposition='hold')
    assert held.status_code == 200, held.json
    returned = move(client, held.json['project'], 'return', current_item(client, item), part)
    assert returned.json['availability']['on_hand'] == quantity
    assert returned.json['availability']['reserved'] == 0
    assert returned.json['availability']['held'] == 0


def test_receipts_bind_project_and_ignore_undeclared_metadata(client, location):
    item = make_item(client, location)
    first, second = create_project(client), create_project(client, '另一个项目')
    body = dict(action='reserve', item_id=item['id'], item_version=item['version'],
                project_version=first['version'], quantity=1, reason='预留', operation_id=uid())
    response = client.post(f"/api/projects/{first['id']}/stock", headers=H, json={**body, 'noise': 1})
    assert response.status_code == 200
    replayed = client.post(f"/api/projects/{first['id']}/stock", headers=H, json={**body, 'noise': 2})
    assert replayed.json == response.json and replayed.headers['X-Inventory-Replayed'] == 'true'
    crossed = client.post(f"/api/projects/{second['id']}/stock", headers=H, json=body)
    assert crossed.status_code == 409
    detail = client.get(f"/api/projects/{first['id']}").json
    assert detail['movements'][-1]['actor'] == 'web'
    assert detail['movements'][-1]['reason'] == '预留'


def test_stock_and_partial_transfer_roll_back_after_mid_transaction_failure(client, app, location, monkeypatch):
    from inventory.projects import service as projects
    from inventory.items import service as items_service
    item, project = make_item(client, location, quantity=3), create_project(client)
    project = move(client, project, 'reserve', item, 2).json['project']
    op = uid()
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('simulated write failure')
    with monkeypatch.context() as patch:
        patch.setattr(projects, 'record_movement', fail)
        with pytest.raises(sqlite3.OperationalError):
            move(client, project, 'checkout', item, 2, disposition='hold', operation_id=op)
    view = availability(client, item)
    assert (view['on_hand'], view['reserved'], view['held']) == (3, 2, 0)
    assert current_project(client, project)['version'] == project['version']
    assert client.get(f'/api/agent/operations/{op}').status_code == 404
    assert len(client.get(f"/api/items/{item['id']}/history").json) == 1
    dest = client.post('/api/locations', headers=H, json=dict(id=uid(), code='FAIL', name='B')).json
    with monkeypatch.context() as patch:
        patch.setattr(items_service, 'change_stock_quantity', fail)
        with pytest.raises(sqlite3.OperationalError):
            transfer(client, item, dest['id'], 1)
    assert len(client.get('/api/items').json) == 1
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM stock_item_events').fetchone()[0] == 0
        assert app.db().execute('SELECT COUNT(*) FROM stock_transfers').fetchone()[0] == 0


def test_competing_reservations_and_duplicate_checkouts_are_serialized(client, app, location):
    item = make_item(client, location, quantity=1)
    projects = [create_project(client, name) for name in ('甲', '乙')]
    password = 'test-password'
    barrier = threading.Barrier(2)
    def run(project, action, operation_id):
        local = app.test_client()
        local.post('/api/login', headers=H, json={'password': password})
        barrier.wait()
        return move(local, project, action, item, 1, disposition='hold', operation_id=operation_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, project, 'reserve', uid()) for project in projects]
        results = [f.result() for f in futures]
    assert sorted(r.status_code for r in results) == [200, 409]
    project = next(r.json['project'] for r in results if r.status_code == 200)
    operation_id = uid()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, project, 'checkout', operation_id) for _ in range(2)]
        results = [f.result() for f in futures]
    assert [r.status_code for r in results] == [200, 200]
    assert results[0].json == results[1].json
    assert sum(r.headers.get('X-Inventory-Replayed') == 'true' for r in results) == 1
    assert availability(client, item)['held'] == 1
    assert availability(client, item)['on_hand'] == 0


def test_field_revert_cannot_restore_intermediate_stock_after_return_or_transfer(client, location):
    item, project = make_item(client, location, quantity=2), create_project(client)
    held = move(client, project, 'checkout', item, 1, disposition='hold')
    returned = move(client, held.json['project'], 'return', current_item(client, item), 1)
    assert returned.status_code == 200
    history = client.get(f"/api/items/{item['id']}/history").json
    for row in history[:2]:
        result = client.post(f"/api/items/{item['id']}/revert", headers=H, json=dict(
            history_id=row['id'], version=current_item(client, item)['version'], operation_id=uid(), reason='撤销旧快照'))
        assert result.status_code == 409 and result.json['code'] == 'stock_committed'
    dest = client.post('/api/locations', headers=H, json=dict(id=uid(), code='MOVE', name='移动目标')).json
    moved = transfer(client, current_item(client, item), dest['id'], 1)
    assert moved.status_code == 200
    for share in (moved.json['source'], moved.json['target']):
        history = client.get(f"/api/items/{share['id']}/history").json[0]
        assert client.post(f"/api/items/{share['id']}/revert", headers=H, json=dict(
            history_id=history['id'], version=share['version'], operation_id=uid(), reason='撤销一侧')).status_code == 409
    # A later ordinary metadata edit can still be undone.
    item = current_item(client, item)
    edited = client.put(f"/api/items/{item['id']}", headers=H, json={
        **item, 'notes': '新备注', 'reason': '改备注', 'operation_id': uid()}).json
    history = client.get(f"/api/items/{item['id']}/history").json[0]
    reverted = client.post(f"/api/items/{item['id']}/revert", headers=H, json=dict(
        history_id=history['id'], version=edited['version'], operation_id=uid(), reason='撤销备注'))
    assert reverted.status_code == 200 and reverted.json['quantity'] == item['quantity']


def test_old_prototype_receipts_and_history_migrate(client, app, location):
    item, project = make_item(client, location, quantity=2), create_project(client)
    op = uid()
    body = dict(action='checkout', item_id=item['id'], item_version=item['version'], project_version=project['version'],
                quantity=1, disposition='hold', reason='旧原型领用', operation_id=op)
    first = client.post(f"/api/agent/projects/{project['id']}/stock", headers=H, json=body)
    with app.app_context(), app.db() as conn:
        conn.execute('UPDATE operations SET payload_hash=?,item_id=? WHERE id=?',
                     (hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(), item['id'], op))
        conn.execute('DELETE FROM stock_item_events')
        conn.execute('DELETE FROM project_schema')
    from app import create_app
    migrated = create_app(app.config['DATA_DIR'], password='test-password', testing=True)
    again = client.post(f"/api/agent/projects/{project['id']}/stock", headers=H, json=body)
    assert again.json == first.json and again.headers['X-Inventory-Replayed'] == 'true'
    with migrated.app_context():
        event = migrated.db().execute('SELECT * FROM stock_item_events WHERE item_id=?', (item['id'],)).fetchone()
        assert event['version'] == current_item(client, item)['version'] and event['operation_id'] == op


def test_mcp_reads_and_partial_move_use_the_same_inventory(client, app, location):
    item, project = make_item(client, location, quantity=3), create_project(client)
    dest = client.post('/api/locations', headers=H, json=dict(id=uid(), code='MCPMOVE', name='MCP 目标')).json
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))
    server = create_server(inventory)
    async def workflow():
        detail = await server.call_tool('get_item', {'item_id': item['id']})
        listed = await server.call_tool('get_project', {})
        materials = await server.call_tool('get_project', {'project_id': project['id']})
        args = dict(item_id=item['id'], location_id=dest['id'], quantity=1, reason='移动', request_key='one-move')
        first = await server.call_tool('move_stock', args)
        again = await server.call_tool('move_stock', args)
        return [json.loads(value[0].text) for value in (detail, listed, materials, first, again)]
    detail, listed, materials, first, again = anyio.run(workflow)
    assert detail['item']['availability']['available'] == 3
    assert listed['projects'][0]['id'] == project['id'] and materials['commitments'] == []
    assert again['replayed'] is True and first['result'] == again['result']
    inventory.close()


def test_web_routes_inherit_auth_and_origin_protection(app, client, location):
    item, project = make_item(client, location), create_project(client)
    anonymous = app.test_client()
    for path in ('/api/projects', f"/api/projects/{project['id']}", f"/api/items/{item['id']}",
                 f"/api/items/{item['id']}/availability"):
        assert anonymous.get(path).status_code == 401
    for path in ('/api/projects', f"/api/projects/{project['id']}/stock", f"/api/items/{item['id']}/move"):
        assert client.post(path, json={}, headers={**H, 'Origin': 'http://evil.test'}).status_code == 403


def test_partial_move_rejects_reserved_stale_unknown_and_missing_locations(client, location):
    item, project = make_item(client, location, quantity=2), create_project(client)
    move(client, project, 'reserve', item, 2)
    result = transfer(client, item, uid(), 1)
    assert result.status_code == 409 and result.json['code'] == 'insufficient_available'
    free = make_item(client, location, quantity=2)
    assert transfer(client, {**free, 'version': 9}, uid(), 1).json['code'] == 'version_conflict'
    assert transfer(client, free, location, 1).json['code'] == 'same_location'
    assert transfer(client, free, uid(), 1).json['code'] == 'location_missing'
    uncertain = make_item(client, location, precision='estimate', quantity=5)
    assert transfer(client, uncertain, uid(), 1).json['code'] == 'quantity_unconfirmed'
    assert current_item(client, item)['quantity'] == 2
    assert len(client.get('/api/items').json) == 3


def test_unrepresentable_quantity_change_is_rejected_without_creating_stock(client, location):
    item, project = make_item(client, location, quantity=1e9), create_project(client)
    result = move(client, project, 'checkout', item, 0.000000001, disposition='hold')
    assert result.status_code == 409 and result.json['code'] == 'quantity_precision'
    assert current_item(client, item)['quantity'] == 1e9
    assert availability(client, item)['held'] == 0
