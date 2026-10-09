"""Project stock invariants. Temporary SQLite only; never the worktree snapshot or port 8765."""
import json

import anyio
import httpx

from app import create_app
from inventory_mcp import InventoryClient, create_server
from test_app import H, app, client, location, payload, uid


def create_project(client, name='温湿度显示器', goal='桌面小装置'):
    operation_id = uid()
    body = dict(id=operation_id, operation_id=operation_id, name=name, goal=goal, reason='建立项目')
    response = client.post('/api/agent/projects', json=body, headers=H)
    assert response.status_code == 201, response.json
    assert response.headers.get('X-Inventory-Replayed') != 'true'
    again = client.post('/api/agent/projects', json=body, headers=H)
    assert again.status_code == 200 and again.headers.get('X-Inventory-Replayed') == 'true'
    assert again.json == response.json
    assert client.post('/api/agent/projects', json={**body, 'name': '另一个名字'}, headers=H).status_code == 409
    return response.json['project']


def make_item(client, location, **extra):
    body = payload(client, location)
    body.update(model='DEV-1', condition='usable', identity='confirmed', unit='块')
    body.update(extra)
    created = client.post('/api/items', json=body, headers=H)
    assert created.status_code == 201, created.json
    return created.json


def move(client, project, action, item=None, quantity=None, *, disposition=None, movement_id=None,
         operation_id=None, project_version=None, item_version=None, reason='试跑库存'):
    body = dict(action=action, operation_id=operation_id or uid(), reason=reason,
                project_version=project['version'] if project_version is None else project_version)
    if item is not None:
        body['item_id'] = item['id']
        body['item_version'] = item['version'] if item_version is None else item_version
    if quantity is not None:
        body['quantity'] = quantity
    if disposition is not None:
        body['disposition'] = disposition
    if movement_id is not None:
        body['movement_id'] = movement_id
    return client.post(f"/api/agent/projects/{project['id']}/stock", json=body, headers=H)


def current_project(client, project):
    return client.get(f"/api/agent/projects/{project['id']}").json['project']


def current_item(client, item):
    return next(row for row in client.get('/api/items').json if row['id'] == item['id'])


def test_design_example_keeps_global_available(client, location):
    """3 tested boards: one share has 2, the other has 1. Reserve, hold, return, consume."""
    other = client.post('/api/locations', headers=H, json=dict(id=uid(), code='B02', name='B02')).json
    first = make_item(client, location, name='开发板 A01', quantity=2)
    second = make_item(client, other['id'], name='开发板 B02', quantity=1)
    board = create_project(client)
    opening = client.get(f"/api/agent/items/{first['id']}/availability").json
    assert opening['available'] == 2
    assert opening['same_model_available'] == 3
    assert opening['same_model_confirmed'] == 3
    assert client.get(f"/api/agent/items/{second['id']}/availability").json['available'] == 1

    operation_id = uid()
    reserved = move(client, board, 'reserve', first, 1, operation_id=operation_id)
    assert reserved.status_code == 200, reserved.json
    view = reserved.json['availability']
    assert (view['on_hand'], view['reserved'], view['held'], view['available'], view['same_model_available']) == (
        2, 1, 0, 1, 2)
    assert view['confirmed_available'] == 1
    replay = move(client, board, 'reserve', first, 1, operation_id=operation_id)
    assert replay.status_code == 200 and replay.headers.get('X-Inventory-Replayed') == 'true'
    assert replay.json['availability']['reserved'] == 1
    assert client.get(f"/api/agent/operations/{operation_id}").json['kind'] == 'project_stock'

    board = current_project(client, board)
    held = move(client, board, 'checkout', first, 1, disposition='hold')
    assert held.status_code == 200, held.json
    view = held.json['availability']
    assert (view['on_hand'], view['reserved'], view['held'], view['available'], view['same_model_available']) == (
        1, 0, 1, 1, 2)
    assert current_item(client, first)['quantity'] == 1
    assert current_item(client, second)['quantity'] == 1
    history = client.get(f"/api/items/{first['id']}/history").json
    assert history[0]['reason'].startswith('[agent] ')

    # The shelf edit cannot resurrect the held board or erase the remaining reservation.
    stale = current_item(client, first)
    blocked = client.put(f"/api/items/{first['id']}", headers=H, json={
        **stale, 'quantity': 2, 'version': stale['version'], 'operation_id': uid(), 'reason': '盘点上调'})
    assert blocked.status_code == 409 and blocked.json['code'] == 'stock_committed'
    note = client.put(f"/api/items/{first['id']}", headers=H, json={
        **stale, 'notes': '只改备注', 'version': stale['version'], 'operation_id': uid(), 'reason': '补备注'})
    assert note.status_code == 200, note.json
    first = note.json
    board = current_project(client, board)
    revert = client.post(f"/api/items/{first['id']}/revert", headers=H, json=dict(
        history_id=history[0]['id'], version=first['version'], operation_id=uid(), reason='拨回领用前数量'))
    assert revert.status_code == 409 and revert.json['code'] == 'stock_committed'

    returned = move(client, board, 'return', first, 1)
    assert returned.status_code == 200, returned.json
    view = returned.json['availability']
    assert (view['on_hand'], view['held'], view['available'], view['same_model_available']) == (2, 0, 2, 3)

    board = current_project(client, board)
    first = current_item(client, first)
    consumed = move(client, board, 'checkout', first, 1, disposition='consume')
    assert consumed.status_code == 200, consumed.json
    view = consumed.json['availability']
    assert (view['on_hand'], view['consumed'], view['held'], view['available'], view['same_model_available']) == (
        1, 1, 0, 1, 2)
    board = current_project(client, board)
    first = current_item(client, first)
    denied = move(client, board, 'return', first, 1)
    assert denied.status_code == 409 and denied.json['code'] == 'insufficient_held'
    restored = move(client, board, 'undo', first, movement_id=consumed.json['movement_id'])
    assert restored.status_code == 200, restored.json
    view = restored.json['availability']
    assert (view['on_hand'], view['consumed'], view['available'], view['same_model_available']) == (2, 0, 2, 3)
    assert current_item(client, second)['quantity'] == 1


def test_estimate_and_unknown_only_take_intent(client, location):
    board = create_project(client)
    estimated = make_item(client, location, name='杜邦线', model='DUPONT', quantity=40, precision='estimate', unit='根')
    unknown = make_item(client, location, name='混装电阻', model='', quantity=None, precision='unknown', unit='袋')
    for row in (estimated, unknown):
        rejected = move(client, board, 'reserve', row, 1)
        assert rejected.status_code == 409 and rejected.json['code'] == 'quantity_unconfirmed'
        assert client.get(f"/api/agent/items/{row['id']}/availability").json['available'] is None
    intended = move(client, board, 'intend', estimated)
    assert intended.status_code == 200, intended.json
    assert intended.json['availability']['formal'] is False
    assert intended.json['availability']['on_hand'] == 40
    assert intended.json['availability']['intents'][0]['project_id'] == board['id']
    assert intended.json['availability']['same_model_available'] is None
    board = current_project(client, board)
    assert move(client, board, 'intend', estimated).json['code'] == 'already_intended'
    cleared = move(client, current_project(client, board), 'clear_intent', estimated)
    assert cleared.status_code == 200 and cleared.json['availability']['intents'] == []


def test_reservations_do_not_cross_projects_units_or_closed_work(client, location):
    board = create_project(client, '项目甲')
    other = create_project(client, '项目乙')
    share = make_item(client, location, quantity=1)
    incoming = make_item(client, location, name='在途板', model='OTHER', quantity=1, condition='incoming')
    assert move(client, board, 'reserve', incoming, 1).json['code'] == 'not_on_hand'
    reserved = move(client, board, 'reserve', share, 1)
    assert reserved.status_code == 200
    share_now = current_item(client, share)
    board = current_project(client, board)
    assert move(client, other, 'checkout', share_now, 1, disposition='hold').json['code'] == 'insufficient_available'
    assert move(client, board, 'reserve', share_now, 1).json['code'] == 'insufficient_available'
    changed = dict(share_now)
    changed['unit'] = '个'
    rejected = client.put(f"/api/items/{share['id']}", headers=H, json={
        **changed, 'version': share_now['version'], 'operation_id': uid(), 'reason': '换单位'})
    assert rejected.json['code'] == 'stock_committed'
    closed = move(client, board, 'close')
    assert closed.status_code == 200 and closed.json['project']['status'] == 'closed'
    assert move(client, closed.json['project'], 'reserve', share_now, 1).json['code'] == 'project_closed'
    released = move(client, closed.json['project'], 'release', share_now, 1)
    assert released.status_code == 200 and released.json['availability']['available'] == 1
    stale = move(client, released.json['project'], 'intend', share, project_version=1)
    assert stale.status_code == 409 and stale.json['code'] == 'version_conflict'


def test_partial_hold_can_be_consumed_and_only_the_latest_movement_undoes(client, location):
    board = create_project(client)
    share = make_item(client, location, quantity=2)
    board = current_project(client, move(client, board, 'reserve', share, 2).json['project'])
    held = move(client, board, 'checkout', share, 1, disposition='hold')
    view = held.json['availability']
    assert (view['on_hand'], view['reserved'], view['held'], view['available']) == (1, 1, 1, 0)
    share = current_item(client, share)
    board = held.json['project']
    used = move(client, board, 'consume', share, 1)
    assert used.json['availability']['consumed'] == 1 and used.json['availability']['held'] == 0
    share = current_item(client, share)
    board = used.json['project']
    older = client.get(f"/api/agent/projects/{board['id']}").json['movements']
    reserve_id = next(row['id'] for row in older if row['action'] == 'reserve')
    assert move(client, board, 'undo', share, movement_id=reserve_id).json['code'] == 'movement_not_reversible'
    undone = move(client, board, 'undo', share, movement_id=used.json['movement_id'])
    assert undone.status_code == 200, undone.json
    assert undone.json['availability']['held'] == 1 and undone.json['availability']['consumed'] == 0


def test_anonymous_project_routes_stay_authenticated(app):
    anonymous = app.test_client()
    assert anonymous.get('/api/agent/projects').status_code == 401
    assert anonymous.post('/api/agent/projects', json={'name': 'x'}, headers=H).status_code == 401


def test_mcp_project_stock_replays_without_a_second_reservation(tmp_path):
    app = create_app(tmp_path / 'data', testing=True)
    web = app.test_client()
    password = (app.config['DATA_DIR'] / 'access-code.txt').read_text().strip()
    assert web.post('/api/login', json={'password': password}, headers=H).status_code == 200
    location = dict(id=uid(), code='A01', name='元件盒')
    assert web.post('/api/locations', json=location, headers=H).status_code == 201
    created = web.post('/api/items', json=payload(web, location['id']), headers=H).json
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))
    server = create_server(inventory)

    async def workflow():
        first = await server.call_tool('project_stock', dict(
            action='create', name='MCP 项目', goal='试跑', reason='建立项目', request_key='once'))
        second = await server.call_tool('project_stock', dict(
            action='create', name='MCP 项目', goal='试跑', reason='建立项目', request_key='once'))
        project_id = json.loads(first[0].text)['result']['project']['id']
        reserved = await server.call_tool('project_stock', dict(
            action='reserve', project_id=project_id, item_id=created['id'], quantity=1,
            reason='预留一块', request_key='reserve-1'))
        repeated = await server.call_tool('project_stock', dict(
            action='reserve', project_id=project_id, item_id=created['id'], quantity=1,
            reason='预留一块', request_key='reserve-1'))
        listed = await server.call_tool('project_stock', dict(action='list'))
        return first, second, reserved, repeated, listed

    first, second, reserved, repeated, listed = anyio.run(workflow)
    assert json.loads(second[0].text)['replayed'] is True
    assert json.loads(repeated[0].text)['replayed'] is True
    body = json.loads(repeated[0].text)['result']
    assert body['availability']['reserved'] == 1
    assert body['availability']['on_hand'] == 3
    assert len(json.loads(listed[0].text)['projects']) == 1
    inventory.close()
