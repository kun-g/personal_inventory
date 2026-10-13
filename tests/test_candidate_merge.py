"""Candidate dedupe and composite merge use temporary inventory and direct apply."""
import io
import json

import pytest
from PIL import Image, ImageDraw

from inventory.batches.service import MergeCandidate, RevertCandidateMerge
from inventory.context import Context
from inventory.errors import DomainError
from inventory.operations import apply
from test_app import H, app, client, location, uid
from stock_helpers import current_item


def upload(client, seed=1):
    out = io.BytesIO()
    image = Image.new('RGB', (100, 80), (seed * 20 % 255, 90, 60))
    ImageDraw.Draw(image).rectangle((seed, 15, 50, 55), fill='white')
    image.save(out, 'PNG')
    result = client.post('/api/photos', headers=H, data={'photo': (io.BytesIO(out.getvalue()), 'x.png')})
    while client.application.run_photo_job():
        pass
    return result.json['id']


def setup(client, location, *, quantity=3, precision='exact', attributes=None, item_photos=1,
         category='数码设备/可穿戴', seed=1):
    photos = [upload(client, seed + offset) for offset in range(item_photos + 1)]
    fields = dict(name='Apple Watch Ultra', model='A2622', category=category,
                  location_id=location, quantity=quantity, precision=precision, unit='件',
                  condition='usable', identity='confirmed', notes='', photos=photos[:-1])
    item = client.post('/api/items', headers=H, json={**fields, 'id': uid(), 'operation_id': uid()}).json
    batch = client.post('/api/batches', headers=H, json=dict(id=uid(), photos=[photos[-1]], location_id=location)).json
    batch = client.post(f"/api/batches/{batch['id']}/manual", headers=H).json
    candidate = batch['candidates'][0]
    candidate.update({**fields, 'photos': [photos[-1]], 'quantity': 2, 'precision': 'exact', 'identity': 'pending'})
    batch = client.put(f"/api/batches/{batch['id']}", headers=H, json={'version': batch['version'], 'candidates': [candidate]}).json
    if attributes:
        # Simulate trusted extraction persisted by the batch worker, not client-supplied attributes.
        with client.application.app_context():
            batch['candidates'][0]['attributes'] = attributes
            conn = client.application.db()
            conn.execute('UPDATE batches SET candidates=? WHERE id=?', (json.dumps(batch['candidates']), batch['id']))
            conn.commit()
    return item, batch


def payload(item, batch, **extra):
    body = dict(operation_id=uid(), version=batch['version'], candidate_id=batch['candidates'][0]['id'],
                item_id=item['id'], item_version=item['version'], attribute_version=0,
                photos=item['photos'] + batch['candidates'][0]['photos'], quantity_mode='same_item',
                reason='用户核对后合并')
    body.update(extra)
    return body


def submit(client, batch, body):
    return client.post(f"/api/batches/{batch['id']}/merge", headers=H, json=body)


def context(app):
    return Context(app.db(), actor='mcp', photo_exists=app.photo_exists, require_user_photo=app.require_user_photo)


def attrs(**parameters):
    return {'capabilities': [], 'parameters': {key: dict(value=value, source='photo', confidence='read', evidence=value)
                                              for key, value in parameters.items()}}


def test_direct_apply_merge_replay_and_atomic_undo(app, client, location):
    document = attrs(color='黑色', serial_number='SECRET-SERIAL-1234')
    item, batch = setup(client, location, attributes=document)
    body = payload(item, batch)
    with app.app_context():
        result = apply(context(app), MergeCandidate(body, target=batch['id']))
        again = apply(context(app), MergeCandidate(body, target=batch['id']))
        assert again.replayed and again.value == result.value
        assert result.value['item']['quantity'] == 3
        assert len(result.value['item']['photos']) == 2
        assert result.value['attribute_version'] == 1
        assert 'SECRET' not in json.dumps(result.value)
        history = app.db().execute('SELECT * FROM history WHERE id=?', (result.value['history_id'],)).fetchone()
        assert history['actor'] == 'mcp' and history['operation_id'] == body['operation_id']
        assert batch['id'] in history['reason']
        undo = RevertCandidateMerge(dict(operation_id=uid(), version=result.value['version'], reason='撤销误合并'), target=body['operation_id'])
        restored = apply(context(app), undo)
        assert apply(context(app), undo).replayed
        assert restored.value['item']['photos'] == item['photos']
        assert app.db().execute('SELECT document FROM item_attributes WHERE item_id=?', (item['id'],)).fetchone()[0] == '{"capabilities": [], "parameters": {}}'
    current = client.get(f"/api/batches/{batch['id']}").json['candidates'][0]
    assert not current['saved'] and 'merged_into' not in current
    assert client.get(f"/api/agent/operations/{body['operation_id']}").json['result'] == result.value


def test_duplicate_signals_threshold_and_private_serial(client, location):
    item, batch = setup(client, location, attributes=attrs(serial_number='PRIVATE-X-9876'))
    p = dict(version=0, operation_id=uid(), reason='记录序列号', document=attrs(serial_number='PRIVATE-X-9876'))
    assert client.put(f"/api/items/{item['id']}/attributes", headers=H, json=p).status_code == 200
    endpoint = f"/api/batches/{batch['id']}/candidates/{batch['candidates'][0]['id']}/duplicates"
    result = client.get(endpoint, query_string={'item_id': item['id']})
    assert result.status_code == 200
    assert result.json['merge_plan']['comparison']['same_identity'] is True
    assert result.json['merge_plan']['comparison']['score'] == 1
    assert 'PRIVATE' not in result.text
    assert '9876' in json.dumps(result.json['merge_plan'])
    assert result.json['merge_plan']['attribute_version'] == 1
    p.update(version=1, operation_id=uid(), document=attrs(serial_number='OTHER-9876'))
    assert client.put(f"/api/items/{item['id']}/attributes", headers=H, json=p).status_code == 200
    assert client.get(endpoint).json['matches'] == []  # Raw serials, not masked suffix, compared.


@pytest.mark.parametrize('left,right,expected', [('exact', 'exact', 'exact'), ('estimate', 'exact', 'estimate'),
                                                ('exact', 'estimate', 'estimate'), ('unknown', 'exact', 'unknown'),
                                                ('exact', 'unknown', 'unknown')])
def test_bulk_quantity_precision(client, location, left, right, expected):
    item, batch = setup(client, location, quantity=None if left == 'unknown' else 3, precision=left)
    row = batch['candidates'][0]
    row.update(precision=right, quantity=None if right == 'unknown' else 2)
    batch = client.put(f"/api/batches/{batch['id']}", headers=H, json={'version': batch['version'], 'candidates': [row]}).json
    body = payload(item, batch)
    body['quantity_mode'] = 'add_stock'
    response = submit(client, batch, body)
    assert response.status_code == 200, response.json
    assert (response.json['item']['quantity'], response.json['item']['precision']) == (None if expected == 'unknown' else 5, expected)


def test_photo_limit_choices_and_immutable_merged_candidate(client, location):
    item, batch = setup(client, location, item_photos=8)
    body = payload(item, batch)
    assert submit(client, batch, body).status_code == 400
    assert len(current_item(client, item)['photos']) == 8
    body['photos'] = body['photos'][1:]
    response = submit(client, batch, body)
    assert response.status_code == 200, response.json
    assert len(response.json['item']['photos']) == 8
    assert client.get(f"/api/items/{item['id']}/revert").status_code == 405
    rejected = client.post(f"/api/items/{item['id']}/revert", headers=H, json=dict(
        version=response.json['item']['version'], operation_id=uid(), reason='单独撤照片', history_id=response.json['history_id']))
    assert rejected.status_code == 409
    current = client.get(f"/api/batches/{batch['id']}").json
    current['candidates'][0].update(saved=False, merged_into=None)
    saved = client.put(f"/api/batches/{batch['id']}", headers=H, json={'version': current['version'], 'candidates': current['candidates']})
    assert saved.json['candidates'][0]['merged_into'] == item['id']


@pytest.mark.parametrize('conflict', ['item_version', 'attribute_version', 'version', 'unit', 'location'])
def test_conflicts_rollback_everything(app, client, location, conflict):
    item, batch = setup(client, location, attributes=attrs(color='蓝色'))
    body = payload(item, batch)
    body['quantity_mode'] = 'add_stock'
    if conflict in ('version', 'item_version', 'attribute_version'):
        body[conflict] += 1
    else:
        row = batch['candidates'][0]
        if conflict == 'unit':
            row['unit'] = '袋'
        elif conflict == 'location':
            row['location_id'] = client.post('/api/locations', headers=H, json=dict(id=uid(), name='另一个盒', code='B')).json['id']
        batch = client.put(f"/api/batches/{batch['id']}", headers=H, json={'version': batch['version'], 'candidates': [row]}).json
        body['version'] = batch['version']
    before = current_item(client, item)
    response = submit(client, batch, body)
    assert response.status_code in (400, 409), response.json
    assert current_item(client, item) == before
    assert client.get(f"/api/items/{item['id']}/attributes").json['version'] == 0
    assert not client.get(f"/api/batches/{batch['id']}").json['candidates'][0]['saved']
    assert client.get(f"/api/agent/operations/{body['operation_id']}").status_code == 404
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM candidate_merges').fetchone()[0] == 0


def test_attribute_conflict_choices_and_undo_boundary(client, location):
    item, batch = setup(client, location, attributes=attrs(color='蓝色'))
    before = dict(operation_id=uid(), version=0, reason='已有颜色', document=attrs(color='红色'))
    assert client.put(f"/api/items/{item['id']}/attributes", headers=H, json=before).status_code == 200
    body = payload(item, batch)
    body.update(attribute_version=1, choices={'attributes.color': 'candidate'})
    result = submit(client, batch, body).json
    for history_id in [1, result['attribute_history_id']]:
        reject = client.post(f"/api/items/{item['id']}/attributes/revert", headers=H, json=dict(
            version=result['attribute_version'], history_id=history_id, reason='只撤属性', operation_id=uid()))
        assert reject.status_code == 409
    response = client.post(f"/api/candidate-merges/{result['merge_id']}/revert", headers=H, json=dict(
        version=result['version'], reason='整次撤销', operation_id=uid()))
    assert response.status_code == 200, response.json
    document = client.get(f"/api/items/{item['id']}/attributes").json
    assert document['document']['parameters']['color']['value'] == '红色'
    reject = client.post(f"/api/items/{item['id']}/attributes/revert", headers=H, json=dict(
        version=document['version'], history_id=document['history'][0]['id'], reason='撤销撤销', operation_id=uid()))
    assert reject.status_code == 409


def test_explicit_separate_item_allows_reused_photo(client, location):
    item, batch = setup(client, location)
    # Link candidate photo to the existing item as if already photographed together.
    assert client.put(f"/api/items/{item['id']}", headers=H, json={**item, 'operation_id': uid(), 'reason': '同框照片',
        'photos': item['photos'] + batch['candidates'][0]['photos']}).status_code == 200
    row = batch['candidates'][0]
    row['selected'] = True
    body = dict(version=batch['version'], operation_id=uid(), candidates=[row])
    assert client.post(f"/api/batches/{batch['id']}/commit", headers=H, json=body).status_code == 409
    body['separate_candidate_ids'] = [row['id']]
    response = client.post(f"/api/batches/{batch['id']}/commit", headers=H, json=body)
    assert response.status_code == 200, response.json
    assert len(client.get('/api/items').json) == 2


def test_mcp_match_merge_replay_and_undo(app, client, location):
    import anyio
    import httpx
    from inventory_mcp import InventoryClient, create_server
    item, batch = setup(client, location, attributes=attrs(serial_number='MCP-PRIVATE-1234'))
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))
    async def run():
        server = create_server(inventory)
        async def invoke(tool, arguments):
            return json.loads((await server.call_tool(tool, arguments))[0].text)
        data = await invoke('get_candidate_duplicates', dict(batch_id=batch['id'], candidate_id=batch['candidates'][0]['id'], item_id=item['id']))
        assert 'MCP-PRIVATE' not in json.dumps(data)
        args = payload(item, batch)
        args.pop('operation_id')
        args.update(batch_id=batch['id'], request_key='merge-once')
        result = await invoke('merge_candidate', args)
        assert result['result']['item']['quantity'] == item['quantity']
        assert (await invoke('merge_candidate', args))['replayed']
        assert 'MCP-PRIVATE' not in json.dumps(result)
        undone = await invoke('revert_change', dict(item_id=result['result']['merge_id'], history_id=0,
                                                   entity='candidate_merge', reason='用户要求撤销', request_key='undo-once'))
        assert undone['result']['reverted']
    try:
        anyio.run(run)
    finally:
        inventory.close()


def test_weighted_matching_rejects_weak_names_and_uses_photo_similarity(app, client, location, monkeypatch):
    from inventory.items.service import candidate_duplicates
    from inventory.items import duplicates
    item, batch = setup(client, location)
    candidate = batch['candidates'][0]
    with app.app_context():
        # Without a serial, every available signal contributes to the weighted score.
        monkeypatch.setattr(duplicates, 'photo_similarity', lambda *args, **kwargs: 0.0)
        candidate.update(name='完全无关物品', model='XYZ999')
        assert candidate_duplicates(app.db(), candidate) == []
        candidate.update(name=item['name'], model=item['model'])
        result = candidate_duplicates(app.db(), candidate)[0]
        assert result['score'] == .75 and result['same_identity'] is False
        monkeypatch.setattr(duplicates, 'photo_similarity', lambda *args, **kwargs: 1.0)
        assert candidate_duplicates(app.db(), candidate)[0]['score'] == 1


def test_local_photo_matching_resized_image_and_blank_image(tmp_path):
    from inventory.items.duplicates import photo_similarity
    image = Image.new('RGB', (100, 80), 'navy')
    ImageDraw.Draw(image).rectangle((20, 10, 60, 40), fill='white')
    left, right, flat = [key * 64 + '.preview.jpg' for key in 'abc']
    image.save(tmp_path / left)
    image.resize((200, 160)).save(tmp_path / right)
    Image.new('RGB', (100, 80), 'white').save(tmp_path / flat)
    assert photo_similarity([left], [right], tmp_path) > .8
    assert photo_similarity([left], [flat], tmp_path) is None
    assert photo_similarity([left], [left], tmp_path) == 1
    assert photo_similarity([left], ['missing'], tmp_path) is None


def test_late_attribute_error_rolls_back_item_history_and_merge_journal(app, client, location, monkeypatch):
    from inventory.items import merging
    item, batch = setup(client, location, attributes=attrs(color='蓝色'))
    def fail(*args, **kwargs):
        raise DomainError('invalid', '注入属性写入失败')
    monkeypatch.setattr(merging, 'set_attributes', fail)
    body = payload(item, batch)
    before_history = client.get(f"/api/items/{item['id']}/history").json
    response = submit(client, batch, body)
    assert response.status_code == 400
    assert current_item(client, item)['version'] == item['version']
    assert client.get(f"/api/items/{item['id']}/history").json == before_history
    assert not client.get(f"/api/batches/{batch['id']}").json['candidates'][0]['saved']
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM stock_item_events').fetchone()[0] == 0
        assert app.db().execute('SELECT COUNT(*) FROM candidate_merges').fetchone()[0] == 0


def test_busy_candidate_and_later_edits_prevent_merge_or_undo(client, location):
    item, batch = setup(client, location)
    body = payload(item, batch)
    response = client.post(f"/api/batches/{batch['id']}/feedback", headers=H, json=dict(
        version=batch['version'], operation_id=uid(), candidate_ids=[body['candidate_id']], opinion='再核对'))
    assert response.status_code == 202
    body['version'] = client.get(f"/api/batches/{batch['id']}").json['version']
    assert submit(client, batch, body).json['code'] == 'busy'


def test_merge_receipt_reuse_and_later_attribute_edit_block_undo(client, location):
    item, batch = setup(client, location, attributes=attrs(color='蓝色'))
    body = payload(item, batch)
    response = submit(client, batch, body)
    assert response.status_code == 200
    result = response.json
    changed = submit(client, batch, {**body, 'quantity_mode': 'add_stock'})
    assert changed.status_code == 409 and changed.json['code'] == 'operation_reused'
    repeated = submit(client, batch, body)
    assert repeated.headers['X-Inventory-Replayed'] == 'true'
    assert client.put(f"/api/items/{item['id']}/attributes", headers=H, json=dict(
        version=1, reason='后来核对', operation_id=uid(), document=attrs(color='银色'))).status_code == 200
    rejected = client.post(f"/api/candidate-merges/{result['merge_id']}/revert", headers=H, json=dict(
        version=result['version'], operation_id=uid(), reason='撤销'))
    assert rejected.status_code == 409 and rejected.json['code'] == 'version_conflict'
    assert client.get(f"/api/batches/{batch['id']}").json['candidates'][0]['saved']


def test_untyped_item_inherits_candidate_type_and_skips_incompatible_fields(client, location):
    mouse_item, mouse_batch = setup(client, location, category='电脑与配件/外设', attributes={
        'capabilities': [], 'item_type': '鼠标',
        'parameters': {'connection': {'value': '蓝牙', 'source': 'photo', 'confidence': 'read', 'evidence': '蓝牙'}},
    })
    merged = submit(client, mouse_batch, payload(mouse_item, mouse_batch))
    assert merged.status_code == 200, merged.json
    mouse = client.get(f"/api/items/{mouse_item['id']}/attributes?reveal=1").json['document']
    assert mouse['item_type'] == '鼠标' and mouse['parameters']['connection']['value'] == '蓝牙'

    keyboard_item, keyboard_batch = setup(client, location, category='电脑与配件/外设', seed=10, attributes={
        'capabilities': [], 'item_type': '键盘',
        'parameters': {'layout': {'value': '87键', 'source': 'photo', 'confidence': 'read', 'evidence': '87键'}},
    })
    saved = submit(client, keyboard_batch, payload(keyboard_item, keyboard_batch))
    assert saved.status_code == 200, saved.json
    keyboard = client.get(f"/api/items/{keyboard_item['id']}/attributes?reveal=1").json['document']
    assert keyboard['item_type'] == '键盘' and keyboard['parameters']['layout']['value'] == '87键'

    typed, incompatible = setup(client, location, category='电脑与配件/外设', seed=20)
    written = client.put(f"/api/items/{typed['id']}/attributes", headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '已是鼠标',
        'document': {'capabilities': [], 'item_type': '鼠标', 'parameters': {
            'connection': {'value': '有线', 'source': 'user', 'confidence': 'confirmed', 'evidence': ''}}}})
    assert written.status_code == 200, written.json
    with client.application.app_context():
        row = incompatible['candidates'][0]
        row['attributes'] = {
            'capabilities': [], 'item_type': '键盘',
            'parameters': {'layout': {'value': '87键', 'source': 'photo', 'confidence': 'read', 'evidence': '87键'}},
        }
        conn = client.application.db()
        conn.execute('UPDATE batches SET candidates=? WHERE id=?', (json.dumps(incompatible['candidates']), incompatible['id']))
        conn.commit()
    plan = client.get(
        f"/api/batches/{incompatible['id']}/candidates/{incompatible['candidates'][0]['id']}/duplicates",
        query_string={'item_id': typed['id']}).json['merge_plan']
    assert any('布局' in warning for warning in plan['warnings'])
    assert any(conflict['field'] == 'attributes.item_type' for conflict in plan['conflicts'])
    kept = submit(client, incompatible, payload(typed, incompatible, attribute_version=written.json['version']))
    assert kept.status_code == 200, kept.json
    after = client.get(f"/api/items/{typed['id']}/attributes?reveal=1").json['document']
    assert after['item_type'] == '鼠标'
    assert after['parameters']['connection']['value'] == '有线'
    assert 'layout' not in after['parameters']


def test_custom_type_merge_keeps_stored_schema_fields(client, location):
    item, batch = setup(client, location, category='电脑与配件/外设', seed=8)
    processor = {'value': 'M1', 'source': 'user', 'confidence': 'confirmed', 'evidence': ''}
    written = client.put(f"/api/items/{item['id']}/attributes", headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '旧处理器',
        'document': {'capabilities': [], 'parameters': {'processor': processor}}})
    assert written.status_code == 200, written.json
    with client.application.app_context():
        row = batch['candidates'][0]
        row['attributes'] = {
            'capabilities': [], 'item_type': '扩展坞',
            'parameters': {'connection': {'value': '蓝牙', 'source': 'photo', 'confidence': 'read', 'evidence': '蓝牙'}},
        }
        conn = client.application.db()
        conn.execute('UPDATE batches SET candidates=? WHERE id=?', (json.dumps(batch['candidates']), batch['id']))
        conn.commit()
    plan = client.get(
        f"/api/batches/{batch['id']}/candidates/{batch['candidates'][0]['id']}/duplicates",
        query_string={'item_id': item['id']}).json['merge_plan']
    assert any('处理器' in warning for warning in plan['warnings'])
    assert any('连接方式' in warning for warning in plan['warnings'])
    merged = submit(client, batch, payload(item, batch, attribute_version=written.json['version']))
    assert merged.status_code == 200, merged.json
    dock = client.get(f"/api/items/{item['id']}/attributes?reveal=1").json['document']
    assert dock['item_type'] == '扩展坞'
    assert dock['parameters']['processor'] == processor
    assert 'connection' not in dock['parameters']

    typed, candidate = setup(client, location, category='电脑与配件/外设', seed=9)
    connection = {'value': '有线', 'source': 'user', 'confidence': 'confirmed', 'evidence': ''}
    mouse = client.put(f"/api/items/{typed['id']}/attributes", headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '已是鼠标',
        'document': {'capabilities': [], 'item_type': '鼠标', 'parameters': {'connection': connection}}})
    assert mouse.status_code == 200, mouse.json
    with client.application.app_context():
        row = candidate['candidates'][0]
        row['attributes'] = {'capabilities': [], 'item_type': '扩展坞', 'parameters': {}}
        conn = client.application.db()
        conn.execute('UPDATE batches SET candidates=? WHERE id=?', (json.dumps(candidate['candidates']), candidate['id']))
        conn.commit()
    chosen = submit(client, candidate, payload(
        typed, candidate, attribute_version=mouse.json['version'],
        choices={'attributes.item_type': 'candidate'}))
    assert chosen.status_code == 200, chosen.json
    after = client.get(f"/api/items/{typed['id']}/attributes?reveal=1").json['document']
    assert after['item_type'] == '扩展坞'
    assert after['parameters']['connection'] == connection


# One non-finite value (is_finite) and one unparsable value (Decimal()); the other
# non-finite spellings are covered by test_stock_moves' arithmetic tests.
@pytest.mark.parametrize('corrupt_quantity', ['NaN', 'not-a-number'])
def test_corrupt_stored_quantity_cannot_crash_or_partially_merge(app, client, location, corrupt_quantity):
    item, batch = setup(client, location)
    body = payload(item, batch)
    body['quantity_mode'] = 'add_stock'
    with app.app_context(), app.db() as conn:
        conn.execute('UPDATE items SET quantity=? WHERE id=?', (corrupt_quantity, item['id']))
    before = current_item(client, item)
    history = client.get(f"/api/items/{item['id']}/history").json
    response = submit(client, batch, body)
    assert response.status_code == 409 and response.json['code'] == 'invalid_quantity'
    assert current_item(client, item) == before
    assert client.get(f"/api/items/{item['id']}/history").json == history
    assert not client.get(f"/api/batches/{batch['id']}").json['candidates'][0]['saved']
    assert client.get(f"/api/agent/operations/{body['operation_id']}").status_code == 404
