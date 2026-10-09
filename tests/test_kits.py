"""Kit prototype (Issue #31): component links, both directions, derived completeness, receipts."""
import json

from test_app import H, app, client, location, payload, uid


def item(client, location_id, **fields):
    data = {**payload(client, location_id), **fields}
    assert client.post('/api/items', json=data, headers=H).status_code == 201
    return data['id']


def place(client, code, name, parent=None):
    loc = dict(id=uid(), code=code, name=name, parent_id=parent)
    assert client.post('/api/locations', json=loc, headers=H).status_code == 201
    return loc['id']


def kit_write(client, kit_id, changes, version, reason='[agent] 组成套装', **extra):
    return client.post(f'/api/items/{kit_id}/kit', headers=H, json={
        'operation_id': uid(), 'reason': reason, 'version': version, 'changes': changes, **extra})


def test_link_query_completeness_and_unlink(client, location):
    drawer = place(client, 'A01-1', '抽屉', location)
    desk = place(client, 'B02', '书桌')
    kit = item(client, location, name='开发套件', quantity=1, unit='套')
    board = item(client, drawer, name='开发板', quantity=1, unit='块')
    speaker = item(client, location, name='音箱', quantity=1, unit='个')
    camera = item(client, desk, name='摄像头', quantity=1, unit='个')
    response = kit_write(client, kit, [
        {'action': 'add', 'component_id': board}, {'action': 'add', 'component_id': speaker},
        {'action': 'add', 'component_id': camera}, {'action': 'add', 'name': '杜邦线', 'quantity': 2, 'unit': '根'}], 0)
    assert response.status_code == 200
    view = response.json
    assert view['version'] == 1 and view['is_kit'] and not view['complete']
    statuses = {c['name']: c['status'] for c in view['components']}
    # A child location of the kit's location still counts as "in the kit".
    assert statuses == {'开发板': 'present', '音箱': 'present', '摄像头': 'elsewhere', '杜邦线': 'unregistered'}
    assert view['counts'] == {'present': 2, 'elsewhere': 1, 'unregistered': 1}
    camera_line = next(c for c in view['components'] if c['name'] == '摄像头')
    assert camera_line['detail'] == '在 书桌'

    reverse = client.get(f'/api/items/{camera}/kit').json
    assert not reverse['is_kit'] and [p['kit']['id'] for p in reverse['part_of']] == [kit]
    assert reverse['part_of'][0]['status'] == 'elsewhere'

    dupont = next(c for c in view['components'] if c['name'] == '杜邦线')
    view = kit_write(client, kit, [{'action': 'remove', 'link_id': camera_line['link_id']},
                                   {'action': 'remove', 'link_id': dupont['link_id']}], 1).json
    assert view['complete'] and view['version'] == 2
    assert client.get(f'/api/items/{camera}/kit').json['part_of'] == []
    history = client.get(f'/api/items/{kit}/kit/history').json
    assert [len(h['after']) for h in history] == [2, 4] and history[0]['reason'] == '[agent] 组成套装'


def test_lend_short_unknown_gone_and_revert(client, location):
    unlocated = place(client, 'UNLOCATED', '未定位')
    kit = item(client, location, name='考拉模块 Ultra', quantity=1, unit='个')
    cables = item(client, location, name='杜邦线', quantity=3, unit='根')
    loose = item(client, unlocated, name='电源适配器', quantity=1, unit='个')
    view = kit_write(client, kit, [{'action': 'add', 'component_id': cables, 'quantity': 2},
                                   {'action': 'add', 'component_id': loose}], 0).json
    assert {c['name']: c['status'] for c in view['components']} == {'杜邦线': 'present', '电源适配器': 'unknown'}
    other = item(client, location, name='另一个套装', quantity=1, unit='套')
    gone = item(client, location, name='旧电脑', quantity=1, unit='台', condition='disposed')
    assert kit_write(client, other, [{'action': 'add', 'component_id': gone}], 0).status_code == 400
    coming = item(client, location, name='在路上的摄像头', quantity=1, unit='个', condition='incoming')
    assert kit_write(client, other, [{'action': 'add', 'component_id': coming}], 0).json['counts'] == {'incoming': 1}
    kit_write(client, other, [{'action': 'remove', 'link_id': client.get(f'/api/items/{other}/kit').json['components'][0]['link_id']}], 1)
    # Two of three cables are already allocated; a second kit cannot claim two more.
    assert kit_write(client, other, [{'action': 'add', 'component_id': cables, 'quantity': 2}], 2).status_code == 409
    assert kit_write(client, other, [{'action': 'add', 'component_id': cables, 'quantity': 1}], 2).status_code == 200
    assert kit_write(client, other, [{'action': 'add', 'component_id': loose, 'unit': '件'}], 3).status_code == 400
    # Cycles are rejected in either direction.
    assert kit_write(client, other, [{'action': 'add', 'component_id': other}], 3).status_code == 400
    assert kit_write(client, other, [{'action': 'add', 'component_id': kit}], 3).status_code == 200
    assert kit_write(client, kit, [{'action': 'add', 'component_id': other}], 1).status_code == 400

    line = next(c for c in view['components'] if c['name'] == '杜邦线')
    lent = kit_write(client, kit, [{'action': 'lend', 'link_id': line['link_id'], 'lent_to': '小车项目'}], 1).json
    assert next(c for c in lent['components'] if c['name'] == '杜邦线')['detail'] == '借给 小车项目'
    lend_history = lent['history_id']

    cable_item = next(i for i in client.get('/api/items').json if i['id'] == cables)
    client.put(f'/api/items/{cables}', headers=H, json={**cable_item, 'operation_id': uid(), 'quantity': 2,
                                                         'reason': '盘点少了一根'})
    returned = kit_write(client, kit, [{'action': 'return', 'link_id': line['link_id']}], 2).json
    assert next(c for c in returned['components'] if c['name'] == '杜邦线')['status'] == 'short'

    lend_again = {'operation_id': uid(), 'reason': '[agent] 撤销借出', 'version': 3, 'history_id': lend_history}
    # The lend is already undone by the return, so reverting it changes nothing.
    assert client.post(f'/api/items/{kit}/kit/revert', json=lend_again, headers=H).status_code == 400
    revert = {'operation_id': uid(), 'reason': '[agent] 撤销归还', 'version': 3, 'history_id': returned['history_id']}
    path = f'/api/items/{kit}/kit/revert'
    first = client.post(path, json=revert, headers=H)
    assert first.status_code == 200 and client.post(path, json=revert, headers=H).json == first.json
    restored = first.json
    assert next(c for c in restored['components'] if c['name'] == '杜邦线')['lent_to'] == '小车项目'
    assert restored['version'] == 4
    assert client.post(path, json={**revert, 'reason': '不同'}, headers=H).status_code == 409


def test_receipts_versions_and_validation(client, location):
    kit = item(client, location, name='套装', quantity=1, unit='套')
    part = item(client, location, name='组件', quantity=1, unit='个')
    args = {'operation_id': uid(), 'reason': '[agent] 加组件', 'version': 0,
            'changes': [{'action': 'add', 'component_id': part}]}
    path = f'/api/items/{kit}/kit'
    first = client.post(path, json=args, headers=H)
    again = client.post(path, json=args, headers=H)
    assert again.json == first.json and again.headers.get('X-Inventory-Replayed') == 'true'
    receipt = client.get(f"/api/agent/operations/{args['operation_id']}").json
    assert receipt['kind'] == 'kit.update' and receipt['result'] == first.json
    assert client.post(path, json={**args, 'reason': '另一个'}, headers=H).status_code == 409
    assert kit_write(client, kit, [{'action': 'add', 'name': '螺丝'}], 0).status_code == 409
    assert kit_write(client, kit, [{'action': 'add', 'component_id': part}], 1).status_code == 409
    for bad in [[], [{'action': 'explode'}], [{'action': 'add', 'name': ''}],
                [{'action': 'add', 'name': '螺丝', 'quantity': 0}], [{'action': 'remove', 'link_id': uid()}]]:
        response = kit_write(client, kit, bad, 1)
        assert response.status_code in (400, 404), bad
    assert kit_write(client, kit, [{'action': 'add', 'name': '螺丝'}], 1, reason='').status_code == 400
    assert len(client.get(f'/api/items/{kit}/kit/history').json) == 1
    assert client.post(path, json=args).status_code == 403
    # Item history and the item itself are untouched by kit writes.
    assert len(client.get(f'/api/items/{kit}/history').json) == 1
    assert json.dumps(client.get(f'/api/items/{part}/kit').json['part_of'][0]['kit']['name'],
                      ensure_ascii=False) == '"套装"'
