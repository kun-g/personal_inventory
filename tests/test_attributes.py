"""Attribute documents stay off the item row and round-trip through receipts."""
from inventory.models.fake import FakeVisionModel
import json

import anyio
import httpx
import pytest

from attributes import (
    SCHEMAS, AttributesInvalid, accept_extraction, consumable_traits, extraction_instructions,
    extraction_prompt, gap_report, keep_masked_originals, mask_document, masked_serial,
    normalize_document, schema_for,
)
from inventory_mcp import InventoryClient, create_server
from test_app import H, app, client, location, payload, photo, uid


def board(client, location, **extra):
    data = payload(client, location)
    data.update(name='ESP32 开发板', model='ESP32-DevKitC-32E', category='开发板与模块/开发板')
    data.update(extra)
    saved = client.post('/api/items', json=data, headers=H)
    assert saved.status_code == 201
    return saved.json


def document(**kwargs):
    facts = {
        'supply_voltage': fact('5V（USB）'),
        'logic_level': fact('3.3V'),
    }
    facts.update(kwargs.pop('parameters', {}))
    return {'capabilities': kwargs.pop('capabilities', [fact('联网'), fact('蓝牙')]), 'parameters': facts, **kwargs}


def fact(value, source='datasheet', confidence='unverified', evidence='乐鑫公开规格，未对照实物'):
    return {'value': value, 'source': source, 'confidence': confidence, 'evidence': evidence}


def put_attributes(client, item, body, version=0, operation=None):
    return client.put(f'/api/agent/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': operation or uid(), 'version': version, 'reason': '补充开发板参数', 'document': body})


def test_schema_hides_templates_and_limits_extraction():
    schema = schema_for('衣物/上装')
    assert schema['parameters']['size']['required'] is True
    assert schema['capabilities'] == []
    assert schema_for('配饰') is None
    text = extraction_instructions('开发板与模块/开发板')
    assert 'photo' in text and 'note' in text and 'narration' in text
    assert '看不清' in text
    assert 'serial_number' not in text and '尺码' not in text and 'isbn' not in text
    phone = extraction_instructions('数码设备/手机与平板')
    assert 'serial_number' in phone and 'isbn' not in phone and 'mcu' not in phone
    clothing = extraction_prompt('衣物/上装')
    assert 'serial_number' not in clothing and 'isbn' not in clothing and 'mcu' not in clothing
    assert 'template' not in json.dumps(schema_for('衣物/上装'), ensure_ascii=False)


def test_normalize_rejects_bad_pairs_unknown_keys_and_unconfirmed_models():
    category = '开发板与模块/开发板'
    normalize_document(category, document(), 'ESP32-DevKitC-32E')
    with pytest.raises(AttributesInvalid, match='来源和置信度'):
        normalize_document(category, document(parameters={'logic_level': fact('3.3V', 'photo', 'confirmed')}), 'ESP32')
    with pytest.raises(AttributesInvalid, match='只能使用该分类列出的能力'):
        normalize_document(category, document(capabilities=[fact('飞行')]), 'ESP32')
    with pytest.raises(AttributesInvalid, match='没有这个参数'):
        normalize_document('衣物/上装', {
            'capabilities': [],
            'parameters': {'serial_number': fact('SN1', 'user', 'confirmed', '')},
        }, '海军蓝/L')
    with pytest.raises(AttributesInvalid, match='型号未确认'):
        normalize_document(category, document(), '')
    with pytest.raises(AttributesInvalid, match='还没有属性模式'):
        normalize_document('配饰', document(), '帽子')
    report = gap_report('书籍与资料/书籍', {'capabilities': [], 'parameters': {}})
    assert [slot['key'] for slot in report['missing']] == ['author']
    assert {slot['key'] for slot in report['optional_missing']} == {'title', 'edition', 'publisher', 'published_year', 'isbn'}


def test_write_is_idempotent_and_invisible_to_the_item_payload(client, location):
    item = board(client, location)
    before = client.get('/api/items').json
    body = document()
    operation = uid()
    saved = put_attributes(client, item, body, operation=operation)
    assert saved.status_code == 200
    view = saved.json
    assert view['version'] == 1
    assert view['history_id']
    assert 'history' not in view
    assert view['document']['parameters']['logic_level']['confidence'] == 'unverified'
    detail = client.get(f'/api/items/{item["id"]}/attributes').json
    assert detail['history'][0]['reason'].startswith('[agent] ')
    assert [slot['key'] for slot in view['missing']] == []
    replayed = put_attributes(client, item, body, operation=operation)
    assert replayed.status_code == 200
    assert replayed.headers['X-Inventory-Replayed'] == 'true'
    assert replayed.json == view
    reused = put_attributes(client, item, document(capabilities=[fact('蓝牙')]), version=0, operation=operation)
    assert reused.status_code == 409
    assert '操作编号已用于其他修改' in reused.json['error']
    stale = put_attributes(client, item, document(capabilities=[fact('蓝牙')]), version=0, operation=uid())
    assert stale.status_code == 409
    assert '属性已被修改' in stale.json['error']
    assert client.get('/api/items').json == before
    edited = client.put(f'/api/items/{item["id"]}', headers=H, json={
        **item, 'name': '改过的开发板', 'operation_id': uid(), 'reason': '只改名称'}).json
    assert edited['name'] == '改过的开发板'
    assert 'document' not in edited
    assert client.get(f'/api/items/{item["id"]}/attributes').json['document'] == view['document']
    assert len(client.get(f'/api/items/{item["id"]}/history').json) == 2


def test_search_uses_attributes_not_notes_and_revert_restores_gaps(client, location):
    networked = board(client, location)
    plain = board(client, location, name='无无线开发板', model='裸控制板')
    noted = board(client, location, name='备注里写了联网', model='只在备注', notes='这板能联网')
    saved = put_attributes(client, networked, document())
    assert saved.status_code == 200
    assert put_attributes(client, plain, document(capabilities=[fact('蓝牙')])).status_code == 200
    found = client.get('/api/attributes/search', query_string={'capability': '联网', 'category': '开发板与模块/开发板'})
    assert found.status_code == 200
    assert [row['id'] for row in found.json['matches']] == [networked['id']]
    phone = payload(client, location)
    phone.update(name='手机', model='Pixel', category='数码设备/手机与平板')
    phone_item = client.post('/api/items', json=phone, headers=H).json
    serial = {'capabilities': [], 'parameters': {'serial_number': fact('PROTO-SN-1', 'user', 'confirmed', '')}}
    written = client.put(f'/api/items/{phone_item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '核对序列号', 'document': serial})
    assert written.status_code == 200
    assert written.json['document']['parameters']['serial_number']['value'] == '•' * 6 + 'SN-1'
    masked = client.get(f'/api/items/{phone_item["id"]}/attributes').json
    assert masked['document']['parameters']['serial_number']['value'] == '•' * 6 + 'SN-1'
    assert masked['history'][0]['after']['parameters']['serial_number']['value'] == masked['document']['parameters']['serial_number']['value']
    assert not masked['history'][0]['reason'].startswith('[agent]')
    revealed = client.get(f'/api/items/{phone_item["id"]}/attributes', query_string={'reveal': '1'}).json
    assert revealed['document']['parameters']['serial_number']['value'] == 'PROTO-SN-1'
    by_serial = client.get('/api/attributes/search', query_string={'parameter': 'serial_number', 'value': 'PROTO-SN-1'})
    assert [row['id'] for row in by_serial.json['matches']] == [phone_item['id']]
    assert by_serial.json['matches'][0]['document']['parameters']['serial_number']['value'] == '•' * 6 + 'SN-1'
    assert client.get('/api/attributes/search', query_string={'capability': '联网'}).json['matches'][0]['id'] == networked['id']
    assert noted['id'] not in [row['id'] for row in client.get('/api/attributes/search', query_string={'capability': '联网'}).json['matches']]
    empty = client.get('/api/attributes/search')
    assert empty.status_code == 400
    reverted = client.post(f'/api/agent/items/{networked["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': saved.json['version'], 'history_id': saved.json['history_id'],
        'reason': '撤销第一次资料补全'})
    assert reverted.status_code == 200
    assert reverted.json['version'] == 2
    assert reverted.json['document']['capabilities'] == []
    assert [slot['key'] for slot in reverted.json['missing']] == ['supply_voltage', 'logic_level']
    assert client.get('/api/attributes/search', query_string={'capability': '联网'}).json['matches'] == []
    again = client.post(f'/api/agent/items/{networked["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': saved.json['version'],
        'history_id': saved.json['history_id'], 'reason': '过期撤销'})
    assert again.status_code == 409


def test_mcp_set_search_and_undo(tmp_path):
    app = create_app_for(tmp_path)
    backend = httpx.WSGITransport(app)
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.MockTransport(backend.handle_request))

    async def workflow():
        server = create_server(inventory)

        async def invoke(tool, **arguments):
            result = await server.call_tool(tool, arguments)
            if isinstance(result, tuple):
                structured = result[1]
                if isinstance(structured, dict) and 'result' in structured:
                    return structured['result']
                return structured
            content = result[0] if isinstance(result, list) else result
            if isinstance(content, list):
                content = content[0]
            return json.loads(content.text)

        location = await invoke('create_location', name='属性盒', code='ATTR')
        photo = tmp_path / 'board.png'
        photo.write_bytes(png())
        created = await invoke('create_item', photos=[{'path': str(photo)}], location_id=location['result']['id'],
                               reason='原型开发板', fields={'name': 'ESP32', 'model': 'ESP32-DevKitC-32E',
                                                         'category': '开发板与模块/开发板'})
        item_id = created['result']['id']
        body = document()
        saved = await invoke('set_item_attributes', item_id=item_id, document=body, reason='按公开规格补能力',
                             request_key='attr-1')
        assert saved['replayed'] is False
        assert saved['result']['document']['capabilities'][0]['value'] == '联网'
        assert 'history' not in saved['result']
        replayed = await invoke('set_item_attributes', item_id=item_id, document=body, reason='按公开规格补能力',
                                request_key='attr-1')
        assert replayed['replayed'] is True
        assert replayed['result'] == saved['result']
        with pytest.raises(Exception, match='request_key'):
            await invoke('set_item_attributes', item_id=item_id, document=body, reason='按公开规格补能力')
        again = await invoke('set_item_attributes', item_id=item_id, document=body, reason='按公开规格补能力',
                             request_key='attr-2')
        assert again['replayed'] is False
        assert again['result']['version'] == 2
        found = await invoke('search_attributes', capability='联网')
        assert [row['id'] for row in found['matches']] == [item_id]
        listed = await invoke('search_items', capability='联网', category='开发板')
        assert [row['id'] for row in listed] == [item_id]
        undone = await invoke('revert_change', item_id=item_id, history_id=saved['result']['history_id'],
                              reason='撤销属性试写', request_key='attr-undo-1', entity='attributes')
        assert undone['result']['version'] == 3
        assert (await invoke('search_attributes', capability='联网'))['matches'] == []
        detail = await invoke('get_item_attributes', item_id=item_id)
        assert detail['missing'][0]['key'] == 'supply_voltage'

    anyio.run(workflow)
    inventory.close()


def test_first_batch_schemas_and_masked_serial():
    assert set(SCHEMAS) == {
        '数码设备/手机与平板', '数码设备/音频', '数码设备/影像', '数码设备/配件', '数码设备/可穿戴',
        '电脑与配件/电脑', '电脑与配件/外设', '电脑与配件/存储',
        '家电/大家电', '家电/小家电',
        '衣物/上装', '衣物/下装', '衣物/内衣', '衣物/运动服', '衣物/鞋袜',
        '书籍与资料/书籍',
        '开发板与模块/开发板', '开发板与模块/功能模块', '开发板与模块/套件',
        '电子元器件/芯片', '电子元器件/被动元件', '电子元器件/分立器件', '电子元器件/机电元件', '电子元器件/连接器',
        '电子工具与耗材/耗材',
    }
    assert 'model' not in schema_for('数码设备/手机与平板')['parameters']
    assert schema_for('数码设备/手机与平板')['parameters']['serial_number']['mask'] is True
    assert schema_for('书籍与资料/书籍')['parameters']['isbn']['identity'] is True
    assert schema_for('书籍与资料/书籍')['parameters']['isbn']['mask'] is False
    assert schema_for('电子工具与耗材/耗材')['shared_with'] == '#35'
    assert schema_for('电子工具与耗材/工具') is None
    assert masked_serial('ABCDEFGH1234') == '•' * 8 + '1234'
    assert masked_serial('1234') == '1234'


def _read(value, evidence, source='photo'):
    return {'value': value, 'source': source, 'confidence': 'read', 'evidence': evidence}


def test_accept_extraction_drops_unclear_and_keeps_grounded_quotes():
    category = '书籍与资料/书籍'
    note = '作者是王小波，ISBN 9787530212345'
    raw = {'capabilities': [], 'parameters': {
        'author': _read('王小波', '作者是王小波', 'note'),
        'isbn': _read('9787530212345', 'ISBN 9787530212345', 'note'),
        'publisher': {'value': '某社', 'source': 'note', 'confidence': 'inferred', 'evidence': '某社'},
    }}
    kept = accept_extraction(category, raw, note=note)
    assert kept['parameters']['author']['value'] == '王小波'
    assert kept['parameters']['isbn']['source'] == 'note'
    assert 'publisher' not in kept['parameters']
    narrated = accept_extraction(category, {'parameters': {
        'author': _read('王小波', '作者王小波', 'narration'),
    }}, photo_notes={'a.jpg': '讲解：作者王小波'}, photos=['a.jpg'])
    assert narrated['parameters']['author']['source'] == 'narration'
    dropped = accept_extraction('开发板与模块/开发板', {
        'capabilities': [
            {'value': '联网', 'source': 'photo', 'confidence': 'inferred', 'evidence': '好像能联网'},
            {'value': '联网', 'source': 'datasheet', 'confidence': 'unverified', 'evidence': '规格书'},
            {'value': '蓝牙', 'source': 'photo', 'confidence': 'inferred', 'evidence': '丝印看不清'},
        ],
        'parameters': {'logic_level': _read('3.3V', '看不清电压', 'note')},
    }, note='没有这句')
    assert dropped == {'capabilities': [], 'parameters': {}}
    photo = accept_extraction('开发板与模块/开发板', {
        'capabilities': [_read('联网', '排针旁印着联网')],
        'parameters': {'logic_level': _read('3.3V', '逻辑电平 3.3V')},
    })
    assert photo['capabilities'][0]['value'] == '联网'
    assert photo['parameters']['logic_level']['confidence'] == 'read'


def test_consumable_traits_share_the_issue_35_spellings(client, location):
    data = payload(client, location)
    data.update(name='锡丝', model='0.8mm', category='电子工具与耗材/耗材')
    item = client.post('/api/items', json=data, headers=H).json
    body = {'capabilities': [], 'parameters': {
        'restock_threshold': fact('少于 1 卷', 'user', 'confirmed', ''),
        'expires_on': fact('2027-01-31', 'user', 'confirmed', ''),
        'moisture_proof': fact('是', 'user', 'confirmed', ''),
    }}
    saved = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '记下耗材属性', 'document': body})
    assert saved.status_code == 200, saved.json
    traits = consumable_traits(saved.json['document'])
    assert traits['threshold'] == {'raw': '少于 1 卷', 'operator': '<', 'quantity': 1, 'unit': '卷'}
    assert traits['expires_on'] == '2027-01-31' and traits['damp_sensitive'] is True
    bad = {'capabilities': [], 'parameters': {'restock_threshold': fact('补货：少于 1 卷', 'user', 'confirmed', '')}}
    rejected = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 1, 'reason': '错误写法', 'document': bad})
    assert rejected.status_code == 400
    assert '写法无效' in rejected.json['error']


def test_recognition_candidate_is_not_written_until_confirm(app, client, location, monkeypatch):
    item = board(client, location)
    candidate = dict(name='ESP32 开发板', category='开发板与模块/开发板', model='ESP32-DevKitC-32E',
                     evidence='丝印', uses='实验', uncertainty='核对电压', confidence='high')
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: candidate)
    app.model_context.model = FakeVisionModel(responses=[candidate, {'capabilities': [], 'parameters': {}}])
    assert app.run_recognition_job()
    job = client.get(f'/api/items/{item["id"]}/recognition').json
    assert 'attributes' not in job['candidate']
    assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0

    def extractor(paths, category, **kwargs):
        return {'capabilities': [_read('联网', '丝印写着联网')], 'parameters': {
            'supply_voltage': {'value': '5V', 'source': 'photo', 'confidence': 'inferred', 'evidence': '5V'},
            'logic_level': _read('3.3V', '逻辑电平 3.3V'),
        }}

    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: candidate)
    app.model_context.model = FakeVisionModel(responses=[candidate, extractor([], "开发板与模块/开发板")])
    assert client.post(f'/api/items/{item["id"]}/recognition', headers=H).status_code == 202
    assert app.run_recognition_job()
    ready = client.get(f'/api/items/{item["id"]}/recognition').json
    attrs = ready['candidate']['attributes']
    assert [row['value'] for row in attrs['capabilities']] == ['联网']
    assert list(attrs['parameters']) == ['logic_level']
    assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0
    confirmed = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '核对识别出的属性', 'document': attrs})
    assert confirmed.status_code == 200
    assert confirmed.json['document']['parameters']['logic_level']['value'] == '3.3V'
    assert client.get(f'/api/items/{item["id"]}/attributes').json['history'][0]['reason'] == '核对识别出的属性'


def test_attribute_extraction_failure_is_logged_and_recognition_completes(app, client, location,
                                                                          monkeypatch, caplog):
    import recognition
    item = board(client, location)
    candidate = dict(name='ESP32 开发板', category='开发板与模块/开发板', model='ESP32-DevKitC-32E',
                     evidence='丝印', uses='实验', uncertainty='核对电压', confidence='high')
    app.model_context.model = FakeVisionModel(responses=[candidate])
    categories = []

    def fail(paths, category, **kwargs):
        categories.append(category)
        raise RuntimeError('extractor unavailable')

    monkeypatch.setattr(recognition, 'extract_attributes', fail)
    assert app.jobs.run_one('recognition')
    assert categories == ['开发板与模块/开发板']
    job = client.get(f'/api/items/{item["id"]}/recognition').json
    assert job['status'] == 'ready'
    assert job['candidate'] == candidate
    assert '属性抽取失败 (RuntimeError)' in caplog.text
    assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0


def test_batch_commit_confirms_attributes_and_drops_a_mismatched_category(app, client, location):
    pid = photo(client)[0]
    bid = uid()
    note = '作者是王小波，ISBN 9787530212345。出版社大概是某社。'

    def groups(paths, *args, **kwargs):
        return [dict(name='黄金时代', model='', category='书籍与资料/书籍', notes='封面',
                     photo_indices=list(range(1, len(paths) + 1)),
                     attributes={'capabilities': [], 'parameters': {
                         'author': _read('王小波', '作者是王小波', 'note'),
                         'isbn': _read('9787530212345', 'ISBN 9787530212345', 'note'),
                         'publisher': {'value': '某社', 'source': 'note', 'confidence': 'inferred', 'evidence': '某社'},
                     }})]

    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: groups(paths))
    assert client.post('/api/batches', json={'id': bid, 'photos': [pid], 'location_id': location, 'note': note}, headers=H).status_code == 201
    assert app.run_batch_job()
    batch = client.get('/api/batches/' + bid).json
    row = batch['candidates'][0]
    assert row['attributes']['parameters']['author']['value'] == '王小波'
    assert 'publisher' not in row['attributes']['parameters']
    assert client.get('/api/items').json == []
    row['selected'] = True
    committed = client.post('/api/batches/' + bid + '/commit', json={
        'version': batch['version'], 'operation_id': uid(), 'candidates': [row]}, headers=H)
    assert committed.status_code == 200, committed.json
    item = client.get('/api/items').json[0]
    view = client.get(f'/api/items/{item["id"]}/attributes').json
    assert view['version'] == 0
    assert view['document']['parameters'] == {}
    kept = client.get('/api/batches/' + bid).json['candidates'][0]
    assert kept['attributes']['parameters']['isbn']['value'] == '9787530212345'

    other = uid()
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: [dict(
        name='旧外套', model='', category='衣物/上装', notes='', photo_indices=[1],
        attributes={'capabilities': [], 'parameters': {'size': _read('L', '吊牌 L')}})])
    import io
    from PIL import Image
    image = io.BytesIO()
    Image.new('RGB', (80, 60), (20, 40, 80)).save(image, 'JPEG')
    uploaded = client.post('/api/photos', data={'photo': (io.BytesIO(image.getvalue()), 'coat.jpg')}, headers=H)
    assert uploaded.status_code == 200
    while app.run_photo_job():
        pass
    assert client.post('/api/batches', json={'id': other, 'photos': [uploaded.json['id']], 'location_id': location}, headers=H).status_code == 201
    assert app.run_batch_job()
    pending = client.get('/api/batches/' + other).json
    clothing = pending['candidates'][0]
    clothing.update(selected=True, category='配饰')
    assert client.post('/api/batches/' + other + '/commit', json={
        'version': pending['version'], 'operation_id': uid(), 'candidates': [clothing]}, headers=H).status_code == 200
    saved = next(row for row in client.get('/api/items').json if row['name'] == '旧外套')
    assert saved['category'] == '配饰'
    assert client.get(f'/api/items/{saved["id"]}/attributes').json['version'] == 0


def test_agent_cannot_self_confirm_and_revert_survives_a_category_change(client, location):
    item = board(client, location)
    rejected = put_attributes(client, item, document(parameters={'logic_level': fact('3.3V', 'user', 'confirmed', '')}))
    assert rejected.status_code == 400
    assert '不能把属性标成用户已确认' in rejected.json['error']
    confirmed = put_attributes(client, item, document(parameters={
        'logic_level': fact('3.3V', 'datasheet', 'confirmed', '乐鑫规格')}))
    assert confirmed.status_code == 400
    assert put_attributes(client, item, document()).status_code == 200

    data = payload(client, location)
    data.update(name='衬衫', model='', category='衣物/上装')
    shirt = client.post('/api/items', json=data, headers=H).json
    first = {'capabilities': [], 'parameters': {
        'size': fact('L', 'user', 'confirmed', ''),
        'color': fact('蓝', 'user', 'confirmed', ''),
    }}
    written = client.put(f'/api/items/{shirt["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '记下尺码', 'document': first})
    assert written.status_code == 200
    changed_size = {'capabilities': [], 'parameters': {
        'size': fact('M', 'user', 'confirmed', ''),
        'color': fact('蓝', 'user', 'confirmed', ''),
    }}
    edited = client.put(f'/api/items/{shirt["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': written.json['version'], 'reason': '改尺码', 'document': changed_size})
    assert edited.status_code == 200
    moved = client.put(f'/api/items/{shirt["id"]}', headers=H, json={
        **shirt, 'category': '配饰', 'operation_id': uid(), 'reason': '改成没有属性模式的分类'})
    assert moved.status_code == 200 and moved.json['category'] == '配饰'
    restored = client.post(f'/api/agent/items/{shirt["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': edited.json['version'], 'history_id': edited.json['history_id'],
        'reason': '分类变了也要能恢复'})
    assert restored.status_code == 200, restored.json
    assert restored.json['document']['parameters']['size']['value'] == 'L'


def test_batch_note_does_not_ground_every_candidate(app, client, location):
    first = photo(client)[0]
    import io
    from PIL import Image
    image = io.BytesIO()
    Image.new('RGB', (80, 60), (9, 40, 90)).save(image, 'JPEG')
    uploaded = client.post('/api/photos', data={'photo': (io.BytesIO(image.getvalue()), 'other.jpg')}, headers=H)
    assert uploaded.status_code == 200
    while app.run_photo_job():
        pass
    second = uploaded.json['id']
    quote = '作者是王小波'

    def groups(paths, *args, **kwargs):
        return [
            dict(name='黄金时代', model='', category='书籍与资料/书籍', notes='封面', photo_indices=[1],
                 attributes={'capabilities': [], 'parameters': {'author': _read(quote, quote, 'note')}}),
            dict(name='另一本', model='', category='书籍与资料/书籍', notes='封底', photo_indices=[2],
                 attributes={'capabilities': [], 'parameters': {'author': _read(quote, quote, 'note')}}),
        ]

    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: groups(paths))
    bid = uid()
    created = client.post('/api/batches', json={
        'id': bid, 'photos': [first, second], 'location_id': location,
        'note': quote, 'photo_notes': {first: quote}}, headers=H)
    assert created.status_code == 201, created.json
    assert app.run_batch_job()
    rows = client.get('/api/batches/' + bid).json['candidates']
    assert rows[0]['attributes']['parameters']['author']['value'] == quote
    assert 'author' not in rows[1].get('attributes', {}).get('parameters', {})


def test_item_list_filters_capabilities_without_leaking_the_document(client, location):
    networked = board(client, location)
    noted = board(client, location, name='备注里写了联网', model='只在备注', notes='这板能联网')
    assert put_attributes(client, networked, document()).status_code == 200
    phone = payload(client, location)
    phone.update(name='手机', model='Pixel', category='数码设备/手机与平板', identity='confirmed')
    phone_item = client.post('/api/items', json=phone, headers=H).json
    serial = 'SN-ABCDEF1234'
    body = {'capabilities': [], 'parameters': {'serial_number': fact(serial, 'user', 'confirmed', '')}}
    assert client.put(f'/api/items/{phone_item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '核对序列号', 'document': body}).status_code == 200
    listing = client.get('/api/items').json
    assert all('document' not in row for row in listing)
    matched = client.get('/api/items', query_string={'capability': '联网'}).json
    assert [row['id'] for row in matched] == [networked['id']]
    assert noted['id'] not in [row['id'] for row in matched]
    by_serial = client.get('/api/items', query_string={'parameter': 'serial_number', 'value': serial}).json
    assert by_serial[0]['id'] == phone_item['id']
    hidden = client.get(f'/api/items/{phone_item["id"]}/attributes').json
    assert hidden['document']['parameters']['serial_number']['value'] == '•' * 9 + '1234'
    assert client.get(f'/api/items/{phone_item["id"]}/attributes', query_string={'reveal': '1'}).json['document']['parameters']['serial_number']['value'] == serial
    missing = client.get('/api/items', query_string={'parameter': 'serial_number'})
    assert missing.status_code == 400


def test_masked_echo_keeps_the_secret_and_receipts_stay_masked(client, location):
    serial = 'ABCDEFGH1234'
    evidence = '机身序列号是 ' + serial
    phone = payload(client, location)
    phone.update(name='手机', model='Pixel', category='数码设备/手机与平板', identity='confirmed')
    item = client.post('/api/items', json=phone, headers=H).json
    body = {'capabilities': [], 'parameters': {
        'serial_number': fact(serial, 'user', 'confirmed', evidence)}}
    written = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '记下序列号', 'document': body})
    assert written.status_code == 200, written.json
    echoed = written.json['document']['parameters']['serial_number']
    assert echoed['value'] == '•' * 8 + '1234'
    assert serial not in echoed['evidence'] and echoed['evidence'].endswith('1234')
    import sqlite3
    stored = sqlite3.connect(client.application.config['DATA_DIR'] / 'inventory.sqlite3')
    stored.row_factory = sqlite3.Row
    receipts = stored.execute(
        "SELECT result FROM operations WHERE kind='attributes' AND item_id=?", (item['id'],)).fetchall()
    stored.close()
    assert receipts and all(serial not in row['result'] for row in receipts)
    seen = client.get(f'/api/items/{item["id"]}/attributes').json
    assert serial not in json.dumps(seen['document'], ensure_ascii=False)
    assert serial not in json.dumps(seen['history'], ensure_ascii=False)
    seen['document']['parameters']['color'] = fact('黑', 'record', 'inferred', '')
    added = client.put(f'/api/agent/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': seen['version'], 'reason': '补上颜色', 'document': seen['document']})
    assert added.status_code == 200, added.json
    revealed = client.get(f'/api/items/{item["id"]}/attributes', query_string={'reveal': '1'}).json
    kept = revealed['document']['parameters']['serial_number']
    assert kept['value'] == serial and kept['evidence'] == evidence
    assert revealed['document']['parameters']['color']['value'] == '黑'
    changed = json.loads(json.dumps(revealed['document']))
    changed['parameters']['serial_number']['value'] = 'ZZZZZZZZ9999'
    rejected = client.put(f'/api/agent/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': revealed['version'], 'reason': '改序列号', 'document': changed})
    assert rejected.status_code == 400 and '不能把属性标成用户已确认' in rejected.json['error']
    bullets = json.loads(json.dumps(revealed['document']))
    bullets['parameters']['serial_number']['value'] = '••••1234'
    refused = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': revealed['version'], 'reason': '写回圆点', 'document': bullets})
    assert refused.status_code == 400 and '不能把打码后的值写回' in refused.json['error']


def test_clearing_attributes_increments_the_version(client, location):
    serial = 'ABCDEFGH1234'
    phone = payload(client, location)
    phone.update(name='另一台手机', model='Pixel', category='数码设备/手机与平板', identity='confirmed')
    item = client.post('/api/items', json=phone, headers=H).json
    body = {'capabilities': [], 'parameters': {'serial_number': fact(serial, 'user', 'confirmed', serial)}}
    written = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '记下序列号', 'document': body})
    assert written.status_code == 200
    cleared = client.post(f'/api/items/{item["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': written.json['version'], 'history_id': written.json['history_id'],
        'reason': '清空属性'})
    assert cleared.status_code == 200, cleared.json
    assert cleared.json['version'] == 2
    assert cleared.json['document']['parameters'] == {}
    undone = client.post(f'/api/items/{item["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': cleared.json['version'], 'history_id': cleared.json['history_id'],
        'reason': '撤销清空'})
    assert undone.status_code == 200, undone.json
    assert undone.json['version'] == 3
    assert client.get(f'/api/items/{item["id"]}/attributes', query_string={'reveal': '1'}).json[
        'document']['parameters']['serial_number']['value'] == serial

    other = payload(client, location)
    other.update(name='第三台', model='Pixel', category='数码设备/手机与平板', identity='confirmed')
    second = client.post('/api/items', json=other, headers=H).json
    first = client.put(f'/api/items/{second["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '第一次', 'document': body}).json
    assert client.post(f'/api/items/{second["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': 1, 'history_id': first['history_id'], 'reason': '清空'}).status_code == 200
    rewritten = {'capabilities': [], 'parameters': {'color': fact('白', 'user', 'confirmed', '')}}
    second_write = client.put(f'/api/items/{second["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 2, 'reason': '重写颜色', 'document': rewritten})
    assert second_write.status_code == 200 and second_write.json['version'] == 3
    stale = client.put(f'/api/items/{second["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 1, 'reason': '过期写回', 'document': body})
    assert stale.status_code == 409
    assert client.get(f'/api/items/{second["id"]}/attributes', query_string={'reveal': '1'}).json[
        'document']['parameters']['color']['value'] == '白'


def test_review_queue_masks_candidate_serials(app, client, location):
    serial = 'ABCDEFGH1234'
    evidence = '机身印着 ' + serial

    def groups(paths, *args, **kwargs):
        return [dict(name='核对手机', model='Pixel', category='数码设备/手机与平板', notes='',
                     photo_indices=[1], attributes={'capabilities': [], 'parameters': {
                         'serial_number': _read(serial, evidence)}})]

    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: groups(paths))
    uploaded = photo(client)[0]
    bid = uid()
    created = client.post('/api/batches', json={
        'id': bid, 'photos': [uploaded], 'location_id': location}, headers=H)
    assert created.status_code == 201, created.json
    assert app.run_batch_job()
    visible = client.get('/api/batches/' + bid).json['candidates'][0]['attributes']['parameters']['serial_number']
    assert visible['value'] == serial and visible['evidence'] == evidence
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    backend = httpx.WSGITransport(app)
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'],
                                httpx.MockTransport(backend.handle_request))

    async def read():
        server = create_server(inventory)
        result = await server.call_tool('list_review_queue', {'batch_id': bid})
        if isinstance(result, tuple):
            payload = result[1]
            if isinstance(payload, dict) and 'result' in payload:
                payload = payload['result']
        else:
            content = result[0] if isinstance(result, list) else result
            if isinstance(content, list):
                content = content[0]
            payload = json.loads(content.text)
        return payload

    queue = anyio.run(read)
    inventory.close()
    batch = queue[0] if isinstance(queue, list) else queue
    hidden = batch['candidates'][0]['attributes']['parameters']['serial_number']
    assert hidden['value'] == '•' * 8 + '1234'
    assert serial not in hidden['evidence'] and hidden['evidence'].endswith('1234')


def test_keep_masked_originals_rejects_other_bullets():
    serial = 'ABCDEFGH1234'
    evidence = '机身序列号是 ' + serial
    stored = {'capabilities': [], 'parameters': {
        'serial_number': fact(serial, 'user', 'confirmed', evidence)}}
    restored = keep_masked_originals(mask_document(stored), stored)
    assert restored['parameters']['serial_number']['value'] == serial
    assert restored['parameters']['serial_number']['evidence'] == evidence
    with pytest.raises(AttributesInvalid, match='不能把打码后的值写回'):
        keep_masked_originals({'capabilities': [], 'parameters': {
            'serial_number': fact('••••1234', 'user', 'confirmed', '')}}, stored)


def create_app_for(tmp_path):
    from app import create_app
    return create_app(tmp_path / 'data', testing=True)


def png():
    import io
    from PIL import Image
    stream = io.BytesIO()
    Image.new('RGB', (40, 30), 'navy').save(stream, format='PNG')
    return stream.getvalue()
