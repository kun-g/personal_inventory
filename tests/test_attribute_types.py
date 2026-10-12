"""Type-level attribute sets, custom parameters, and adopted batch writes."""
import json
import sqlite3
import subprocess
import sys

from inventory.errors import DomainError
from inventory.items.attribute_schema import (
    ITEM_TYPE, AttributesInvalid, gap_report, normalize_document, schema_for, suggest_item_type,
)
from inventory.models.fake import FakeVisionModel
from test_app import H, app, client, location, payload, photo, uid
from test_attributes import _read, fact


def test_each_type_keeps_its_own_fields_and_legacy_documents_still_round_trip():
    mouse = schema_for('电脑与配件/外设')['types']['鼠标']['parameters']
    monitor = schema_for('电脑与配件/外设')['types']['显示器']['parameters']
    assert list(mouse) == ['connection']
    assert mouse['connection']['choices'] == ['有线', '2.4G', '蓝牙']
    assert list(monitor) == ['size', 'resolution', 'interfaces']
    assert 'processor' not in schema_for('电脑与配件/外设')['parameters']
    assert 'processor' in schema_for('电脑与配件/电脑')['parameters']
    assert 'processor' in schema_for('电脑与配件/存储')['parameters']
    phone = gap_report('数码设备/手机与平板', {'capabilities': [], 'parameters': {}, ITEM_TYPE: '手机'})
    assert {slot['key'] for slot in phone['optional_missing']} == {'color', 'storage', 'serial_number'}
    assert phone['missing'] == []
    peripheral = gap_report('电脑与配件/外设', {'capabilities': [], 'parameters': {}, ITEM_TYPE: '鼠标'})
    assert {slot['key'] for slot in peripheral['optional_missing']} == {'connection', 'serial_number'}
    assert 'processor' not in {slot['key'] for slot in peripheral['optional_missing'] + peripheral['missing']}
    appliance = gap_report('家电/大家电', {'capabilities': [], 'parameters': {}, ITEM_TYPE: '冰箱'})
    assert {slot['key'] for slot in appliance['optional_missing']} == {'capacity', 'power'}
    legacy = {'capabilities': [], 'parameters': {'processor': fact('M1', 'user', 'confirmed', '')}}
    assert normalize_document('电脑与配件/外设', legacy, '')['parameters']['processor']['value'] == 'M1'
    with pytest_raises(AttributesInvalid, match='没有这个参数'):
        normalize_document('电脑与配件/外设', {**legacy, ITEM_TYPE: '鼠标'}, '')
    with pytest_raises(AttributesInvalid, match='写法无效'):
        normalize_document('电脑与配件/外设', {
            'capabilities': [], ITEM_TYPE: '鼠标',
            'parameters': {'connection': fact('无线', 'user', 'confirmed', '')},
        }, '')
    custom = normalize_document('配饰', {
        'capabilities': [], ITEM_TYPE: '帽子',
        'parameters': {'帽围': fact('58cm', 'user', 'confirmed', '')},
    }, '')
    assert custom[ITEM_TYPE] == '帽子' and custom['parameters']['帽围']['value'] == '58cm'
    with pytest_raises(AttributesInvalid, match='还没有属性模式'):
        normalize_document('配饰', {
            'capabilities': [fact('联网')], 'parameters': {},
        }, '帽子')
    with pytest_raises(AttributesInvalid, match='已有字段重名'):
        normalize_document('电脑与配件/外设', {
            'capabilities': [], ITEM_TYPE: '扩展坞',
            'parameters': {'connection': fact('蓝牙', 'user', 'confirmed', '')},
        }, '')
    kept_connection = normalize_document('电脑与配件/外设', {
        'capabilities': [], ITEM_TYPE: '扩展坞',
        'parameters': {'connection': fact('有线', 'user', 'confirmed', '')},
    }, '', stored={'capabilities': [], 'parameters': {'connection': fact('有线', 'user', 'confirmed', '')}})
    assert kept_connection[ITEM_TYPE] == '扩展坞'
    assert kept_connection['parameters']['connection']['value'] == '有线'
    with pytest_raises(AttributesInvalid, match='serial_number'):
        normalize_document('配饰', {
            'capabilities': [],
            'parameters': {'SN': fact('ABC12345', 'user', 'confirmed', '')},
        }, '')
    assert suggest_item_type('电脑与配件/外设', name='罗技鼠标', document=legacy) == '鼠标'
    assert suggest_item_type('电脑与配件/外设', name='键鼠套装', document={
        'parameters': {'connection': {}}}) == ''
    assert suggest_item_type('电脑与配件/外设', name='屏幕', document={
        'parameters': {'resolution': {}}}) == '显示器'


def pytest_raises(error, match):
    import pytest
    return pytest.raises(error, match=match)


def test_saved_types_are_searchable_and_preview_does_not_write(client, location):
    mouse = payload(client, location)
    mouse.update(name='罗技鼠标', model='M720', category='电脑与配件/外设')
    item = client.post('/api/items', json=mouse, headers=H).json
    legacy = {'capabilities': [], 'parameters': {'processor': fact('M1', 'user', 'confirmed', '')}}
    written = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '保留旧字段', 'document': legacy})
    assert written.status_code == 200, written.json
    assert 'processor' not in {slot['key'] for slot in written.json['optional_missing']}
    typed = {'capabilities': [], ITEM_TYPE: '鼠标', 'parameters': {
        'processor': fact('M1', 'user', 'confirmed', ''),
        'connection': fact('蓝牙', 'user', 'confirmed', '')}}
    changed = {'capabilities': [], ITEM_TYPE: '鼠标', 'parameters': {
        'processor': fact('M2', 'user', 'confirmed', ''),
        'connection': fact('蓝牙', 'user', 'confirmed', '')}}
    refused = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 1, 'reason': '改掉旧字段', 'document': changed})
    assert refused.status_code == 400 and '没有这个参数' in refused.json['error']
    kept = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 1, 'reason': '改成鼠标', 'document': typed})
    assert kept.status_code == 200, kept.json
    assert kept.json['document']['parameters']['processor']['value'] == 'M1'
    cleared = {'capabilities': [], ITEM_TYPE: '鼠标', 'parameters': {
        'connection': fact('蓝牙', 'user', 'confirmed', '')}}
    # Omitting the retained processor is what removes it.
    replaced = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 2, 'reason': '去掉旧字段', 'document': cleared})
    assert replaced.status_code == 200, replaced.json
    assert replaced.json['document'][ITEM_TYPE] == '鼠标'
    assert 'processor' not in {slot['key'] for slot in replaced.json['missing'] + replaced.json['optional_missing']}
    fridge = payload(client, location)
    fridge.update(name='冰箱', model='', category='家电/大家电')
    appliance = client.post('/api/items', json=fridge, headers=H).json
    assert client.put(f'/api/items/{appliance["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '记下容量',
        'document': {'capabilities': [], ITEM_TYPE: '冰箱', 'parameters': {
            'capacity': fact('400L', 'user', 'confirmed', '')}}}).status_code == 200
    hat = payload(client, location)
    hat.update(name='帽子', model='', category='配饰')
    accessory = client.post('/api/items', json=hat, headers=H).json
    assert client.put(f'/api/items/{accessory["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '记下帽围',
        'document': {'capabilities': [], ITEM_TYPE: '帽子', 'parameters': {
            '帽围': fact('58cm', 'user', 'confirmed', '')}}}).status_code == 200
    by_type = client.get('/api/items', query_string={ITEM_TYPE: '鼠标'}).json
    assert [row['id'] for row in by_type] == [item['id']]
    assert all('document' not in row for row in by_type)
    by_connection = client.get('/api/attributes/search', query_string={'parameter': 'connection', 'value': '蓝牙'}).json
    assert [row['id'] for row in by_connection['matches']] == [item['id']]
    by_capacity = client.get('/api/items', query_string={'parameter': 'capacity', 'value': '400L'}).json
    assert [row['id'] for row in by_capacity] == [appliance['id']]
    assert client.get('/api/attributes/search', query_string={ITEM_TYPE: '冰箱'}).json['matches'][0]['id'] == appliance['id']

    other = payload(client, location)
    other.update(name='另一只罗技鼠标', model='', category='电脑与配件/外设')
    pending = client.post('/api/items', json=other, headers=H).json
    assert client.put(f'/api/items/{pending["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '旧文档',
        'document': legacy}).status_code == 200
    data = client.application.config['DATA_DIR']
    before = _documents(data)
    completed = subprocess.run(
        [sys.executable, 'manage.py', 'preview-attribute-types', '--data', str(data)],
        check=True, capture_output=True, text=True)
    preview = json.loads(completed.stdout)
    assert preview['applied'] is False
    assert preview['suggestions'] == [{
        'item_id': pending['id'], 'name': '另一只罗技鼠标', 'category': '电脑与配件/外设', ITEM_TYPE: '鼠标',
    }]
    assert _documents(data) == before
    assert client.get(f'/api/items/{pending["id"]}/attributes').json['document'].get(ITEM_TYPE) in (None, '')


def test_batch_adoption_is_atomic_and_retry_does_not_write_twice(app, client, location, monkeypatch):
    pid = photo(client)[0]
    bid = uid()

    def groups(paths, *args, **kwargs):
        return [dict(name='办公鼠标', model='M720', category='电脑与配件/外设', notes='',
                     photo_indices=[1], attributes={'capabilities': [], 'parameters': {
                         'connection': _read('蓝牙', '连接方式蓝牙'),
                         'processor': _read('M1', '处理器 M1')}})]

    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: groups(paths))
    assert client.post('/api/batches', json={'id': bid, 'photos': [pid], 'location_id': location}, headers=H).status_code == 201
    assert app.run_batch_job()
    batch = client.get('/api/batches/' + bid).json
    row = batch['candidates'][0]
    assert row['attributes'][ITEM_TYPE] == '鼠标'
    assert list(row['attributes']['parameters']) == ['connection']
    row['selected'] = True
    operation = uid()
    skipped = client.post('/api/batches/' + bid + '/commit', json={
        'version': batch['version'], 'operation_id': operation, 'candidates': [row]}, headers=H)
    assert skipped.status_code == 200, skipped.json
    saved_id = client.get('/api/items').json[0]['id']
    assert client.get(f'/api/items/{saved_id}/attributes').json['version'] == 0
    assert client.get('/api/batches/' + bid).json['candidates'][0]['attributes']['parameters']['connection']['value'] == '蓝牙'

    # The item already exists, so build a fresh batch for the write and the conflict.
    second = uid()
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: groups(paths))
    uploaded = _upload(client, (90, 20, 40))
    assert client.post('/api/batches', json={
        'id': second, 'photos': [uploaded], 'location_id': location}, headers=H).status_code == 201
    assert app.run_batch_job()
    pending = client.get('/api/batches/' + second).json
    candidate = pending['candidates'][0]
    candidate.update(selected=True, attribute_selection={
        ITEM_TYPE: '鼠标', 'parameters': {'connection': '无线'}, 'capabilities': []})
    refused = client.post('/api/batches/' + second + '/commit', json={
        'version': pending['version'], 'operation_id': uid(), 'candidates': [candidate]}, headers=H)
    assert refused.status_code == 400, refused.json
    assert '写法无效' in refused.json['error']
    assert client.get('/api/batches/' + second).json['version'] == pending['version']
    names = [item['name'] for item in client.get('/api/items').json]
    assert names.count('办公鼠标') == 1

    candidate['attribute_selection'] = {ITEM_TYPE: '鼠标', 'parameters': {'connection': '蓝牙'}, 'capabilities': []}
    adopted = uid()
    committed = client.post('/api/batches/' + second + '/commit', json={
        'version': pending['version'], 'operation_id': adopted, 'candidates': [candidate]}, headers=H)
    assert committed.status_code == 200, committed.json
    created = next(item for item in client.get('/api/items').json if item['id'] != saved_id and item['name'] == '办公鼠标')
    view = client.get(f'/api/items/{created["id"]}/attributes').json
    assert view['version'] == 1
    assert view['document']['parameters']['connection']['source'] == 'photo'
    replayed = client.post('/api/batches/' + second + '/commit', json={
        'version': pending['version'], 'operation_id': adopted, 'candidates': [candidate]}, headers=H)
    assert replayed.headers['X-Inventory-Replayed'] == 'true'
    assert client.get(f'/api/items/{created["id"]}/attributes').json['version'] == 1

    third = uid()
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: [dict(
        name='旧外套', model='', category='衣物/上装', notes='', photo_indices=[1],
        attributes={'capabilities': [], 'parameters': {'size': _read('L', '吊牌 L')}})])
    coat = _upload(client, (10, 80, 30))
    assert client.post('/api/batches', json={'id': third, 'photos': [coat], 'location_id': location}, headers=H).status_code == 201
    assert app.run_batch_job()
    clothing = client.get('/api/batches/' + third).json
    outfit = clothing['candidates'][0]
    outfit.update(selected=True, category='配饰', attribute_selection={
        ITEM_TYPE: '', 'parameters': {'size': 'L'}, 'capabilities': []})
    moved = client.post('/api/batches/' + third + '/commit', json={
        'version': clothing['version'], 'operation_id': uid(), 'candidates': [outfit]}, headers=H)
    assert moved.status_code == 200, moved.json
    saved = next(item for item in client.get('/api/items').json if item['name'] == '旧外套')
    assert saved['category'] == '配饰'
    kept = client.get(f'/api/items/{saved["id"]}/attributes').json
    assert kept['version'] == 1 and kept['document']['parameters']['size']['value'] == 'L'

    fourth = uid()
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: groups(paths))
    again = _upload(client, (30, 30, 120))
    assert client.post('/api/batches', json={'id': fourth, 'photos': [again], 'location_id': location}, headers=H).status_code == 201
    assert app.run_batch_job()
    conflicted = client.get('/api/batches/' + fourth).json
    row = conflicted['candidates'][0]
    row.update(selected=True, attribute_selection={
        ITEM_TYPE: '鼠标', 'parameters': {'connection': '蓝牙'}, 'capabilities': []})
    before = len(client.get('/api/items').json)

    def clash(*args, **kwargs):
        raise DomainError('version_conflict', '属性已被修改，请重新查看')

    monkeypatch.setattr('inventory.items.service.set_attributes', clash)
    blocked = client.post('/api/batches/' + fourth + '/commit', json={
        'version': conflicted['version'], 'operation_id': uid(), 'candidates': [row]}, headers=H)
    assert blocked.status_code == 409
    assert len(client.get('/api/items').json) == before
    assert client.get('/api/batches/' + fourth).json['version'] == conflicted['version']


def test_web_adoption_survives_agent_commit_and_selection_serials_stay_masked(app, client, location):
    MCP = {**H, 'X-Inventory-Actor': 'mcp'}
    item, batch = __import__('test_candidate_merge', fromlist=['setup']).setup(
        client, location, category='电脑与配件/外设', attributes={
            'capabilities': [], ITEM_TYPE: '鼠标',
            'parameters': {
                'connection': _read('蓝牙', '连接方式蓝牙'),
                'serial_number': _read('SECRET-MOUSE-1234', '序列号 SECRET-MOUSE-1234'),
            },
        })
    del item
    row = batch['candidates'][0]
    row['attribute_selection'] = {
        ITEM_TYPE: '鼠标', 'capabilities': [],
        'parameters': {'connection': '有线', 'serial_number': 'SECRET-MOUSE-1234'},
    }
    saved = client.put(f"/api/batches/{batch['id']}", headers=H, json={
        'version': batch['version'], 'candidates': [row]})
    assert saved.status_code == 200, saved.json
    stored = saved.json['candidates'][0]['attribute_selection']
    assert stored['adopted_by'] == 'web'
    assert stored['parameters']['serial_number'] == 'SECRET-MOUSE-1234'
    hidden = client.get(f"/api/batches/{batch['id']}", headers=MCP)
    assert hidden.status_code == 200
    assert 'SECRET-MOUSE' not in hidden.get_data(as_text=True)
    visible = client.get(f"/api/batches/{batch['id']}")
    assert 'SECRET-MOUSE-1234' in visible.get_data(as_text=True)
    forged = client.put(f"/api/batches/{batch['id']}", headers=MCP, json={
        'version': saved.json['version'], 'candidates': [row], 'reason': '代理改采用'})
    assert forged.status_code == 400 and '不能代为采用' in forged.json['error']
    commit = client.post(f"/api/batches/{batch['id']}/commit", headers=MCP, json={
        'operation_id': uid(), 'version': saved.json['version'], 'candidate_ids': [row['id']],
        'changes': {row['id']: {'attribute_selection': {ITEM_TYPE: '键盘', 'parameters': {}, 'capabilities': []}}},
        'reason': '伪造采用'})
    assert commit.status_code == 400
    operation = uid()
    adopted = client.post(f"/api/batches/{batch['id']}/commit", headers=MCP, json={
        'operation_id': operation, 'version': saved.json['version'], 'candidate_ids': [row['id']], 'reason': '确认用户采用'})
    assert adopted.status_code == 200, adopted.json
    assert 'SECRET-MOUSE' not in adopted.get_data(as_text=True)
    replayed = client.post(f"/api/batches/{batch['id']}/commit", headers=MCP, json={
        'operation_id': operation, 'version': saved.json['version'], 'candidate_ids': [row['id']], 'reason': '确认用户采用'})
    assert replayed.headers['X-Inventory-Replayed'] == 'true'
    assert 'SECRET-MOUSE' not in replayed.get_data(as_text=True)
    receipt = client.get(f'/api/operations/{operation}', headers=MCP)
    assert receipt.status_code == 200
    assert 'SECRET-MOUSE' not in receipt.get_data(as_text=True)
    view = client.get(f"/api/items/{row['id']}/attributes?reveal=1").json
    assert view['document'][ITEM_TYPE] == '鼠标'
    assert view['document']['parameters']['connection'] == {
        'value': '有线', 'source': 'user', 'confidence': 'confirmed', 'evidence': ''}
    assert view['document']['parameters']['serial_number']['source'] == 'photo'


def test_agent_feedback_response_masks_serials(client, location):
    MCP = {**H, 'X-Inventory-Actor': 'mcp'}
    setup = __import__('test_candidate_merge', fromlist=['setup']).setup
    _, visible = setup(client, location, category='电脑与配件/外设', seed=30, attributes={
        'capabilities': [], ITEM_TYPE: '鼠标',
        'parameters': {'serial_number': _read('SECRET-WEB-1111', '序列号 SECRET-WEB-1111')},
    })
    web = client.post(f"/api/batches/{visible['id']}/feedback", headers=H, json={
        'operation_id': uid(), 'version': visible['version'],
        'candidate_ids': [visible['candidates'][0]['id']], 'opinion': '再看一眼序列号'})
    assert web.status_code == 202, web.json
    assert 'SECRET-WEB-1111' in web.get_data(as_text=True)
    _, hidden = setup(client, location, category='电脑与配件/外设', seed=40, attributes={
        'capabilities': [], ITEM_TYPE: '鼠标',
        'parameters': {'serial_number': _read('SECRET-AGENT-2222', '序列号 SECRET-AGENT-2222')},
    })
    operation = uid()
    agent = client.post(f"/api/batches/{hidden['id']}/feedback", headers=MCP, json={
        'operation_id': operation, 'version': hidden['version'],
        'candidate_ids': [hidden['candidates'][0]['id']], 'opinion': '再看一眼序列号', 'reason': '重新整理'})
    assert agent.status_code == 202, agent.json
    assert 'SECRET-AGENT' not in agent.get_data(as_text=True)
    receipt = client.get(f'/api/operations/{operation}', headers=MCP)
    assert 'SECRET-AGENT' not in receipt.get_data(as_text=True)


def test_type_only_parameter_without_a_type_names_the_candidate(client, location):
    setup = __import__('test_candidate_merge', fromlist=['setup']).setup
    _, batch = setup(client, location, category='电脑与配件/外设', seed=6, attributes={
        'capabilities': [], ITEM_TYPE: '键盘',
        'parameters': {'layout': _read('87键', '布局 87键')},
    })
    row = batch['candidates'][0]
    row.update(name='办公键盘', selected=True, attribute_selection={
        'parameters': {'layout': '87键'}, 'capabilities': []})
    before = {item['id'] for item in client.get('/api/items').json}
    refused = client.post(f"/api/batches/{batch['id']}/commit", headers=H, json={
        'version': batch['version'], 'operation_id': uid(), 'candidates': [row]})
    assert refused.status_code == 400, refused.json
    assert '办公键盘' in refused.json['error'] and '没有这个参数' in refused.json['error']
    assert refused.json['details'] == {'candidate_id': row['id'], 'name': '办公键盘'}
    assert {item['id'] for item in client.get('/api/items').json} == before
    row['attribute_selection'] = {ITEM_TYPE: '键盘', 'parameters': {'layout': '87键'}, 'capabilities': []}
    adopted = client.post(f"/api/batches/{batch['id']}/commit", headers=H, json={
        'version': batch['version'], 'operation_id': uid(), 'candidates': [row]})
    assert adopted.status_code == 200, adopted.json
    saved = client.get(f"/api/items/{row['id']}/attributes?reveal=1").json['document']
    assert saved[ITEM_TYPE] == '键盘' and saved['parameters']['layout']['value'] == '87键'


def test_switching_a_mouse_to_a_dock_keeps_the_stored_connection(client, location):
    mouse = payload(client, location)
    mouse.update(name='待改成扩展坞', model='', category='电脑与配件/外设')
    item = client.post('/api/items', json=mouse, headers=H).json
    connection = fact('有线', 'user', 'confirmed', '')
    written = client.put(f"/api/items/{item['id']}/attributes", headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '先记成鼠标',
        'document': {'capabilities': [], ITEM_TYPE: '鼠标', 'parameters': {'connection': connection}}})
    assert written.status_code == 200, written.json
    kept = client.put(f"/api/items/{item['id']}/attributes", headers=H, json={
        'operation_id': uid(), 'version': written.json['version'], 'reason': '改成扩展坞',
        'document': {'capabilities': [], ITEM_TYPE: '扩展坞', 'parameters': {'connection': connection}}})
    assert kept.status_code == 200, kept.json
    assert kept.json['document'][ITEM_TYPE] == '扩展坞'
    assert kept.json['document']['parameters']['connection']['value'] == '有线'
    refused = client.put(f"/api/items/{item['id']}/attributes", headers=H, json={
        'operation_id': uid(), 'version': kept.json['version'], 'reason': '改掉连接方式',
        'document': {'capabilities': [], ITEM_TYPE: '扩展坞', 'parameters': {
            'connection': fact('蓝牙', 'user', 'confirmed', '')}}})
    assert refused.status_code == 400 and '已有字段重名' in refused.json['error']


def _upload(client, color):
    import io
    from PIL import Image
    image = io.BytesIO()
    Image.new('RGB', (80, 60), color).save(image, 'JPEG')
    uploaded = client.post('/api/photos', data={'photo': (io.BytesIO(image.getvalue()), 'item.jpg')}, headers=H)
    assert uploaded.status_code == 200, uploaded.json
    while client.application.run_photo_job():
        pass
    return uploaded.json['id']


def _documents(data):
    conn = sqlite3.connect(f'file:{data / "inventory.sqlite3"}?mode=ro', uri=True)
    try:
        return sorted(conn.execute('SELECT item_id, document, version FROM item_attributes').fetchall())
    finally:
        conn.close()
