"""Attribute documents stay off the item row and round-trip through receipts."""
import json

import anyio
import httpx
import pytest

from attributes import AttributesInvalid, extraction_instructions, gap_report, normalize_document, schema_for
from inventory_mcp import InventoryClient, create_server
from test_app import H, app, client, location, payload, uid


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
    assert 'source 固定为 photo' in text
    assert '不要根据型号查资料' in text
    assert 'serial_number' in text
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
    assert report['optional_missing'][0]['key'] == 'isbn'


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
    assert view['document']['parameters']['logic_level']['confidence'] == 'unverified'
    assert view['history'][0]['reason'].startswith('[agent] ')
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
    assert put_attributes(client, networked, document()).status_code == 200
    assert put_attributes(client, plain, document(capabilities=[fact('供电')], parameters={
        'supply_voltage': fact('5V'), 'logic_level': fact('5V')})).status_code == 200
    found = client.get('/api/attributes/search', query_string={'capability': '联网', 'category': '开发板与模块/开发板'})
    assert found.status_code == 200
    assert [row['id'] for row in found.json['matches']] == [networked['id']]
    serial = document(parameters={'serial_number': fact('PROTO-SN-1', 'user', 'confirmed', '')})
    written = put_attributes(client, networked, serial, version=1)
    assert written.status_code == 200
    by_serial = client.get('/api/attributes/search', query_string={'parameter': 'serial_number', 'value': 'PROTO-SN-1'})
    assert [row['id'] for row in by_serial.json['matches']] == [networked['id']]
    assert client.get('/api/attributes/search', query_string={'capability': '联网'}).json['matches'][0]['id'] == networked['id']
    assert noted['id'] not in [row['id'] for row in client.get('/api/attributes/search', query_string={'capability': '联网'}).json['matches']]
    empty = client.get('/api/attributes/search')
    assert empty.status_code == 400
    reverted = client.post(f'/api/agent/items/{networked["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': written.json['version'], 'history_id': written.json['history'][-1]['id'],
        'reason': '撤销第一次资料补全'})
    assert reverted.status_code == 200
    assert reverted.json['version'] == 0
    assert reverted.json['document']['capabilities'] == []
    assert [slot['key'] for slot in reverted.json['missing']] == ['supply_voltage', 'logic_level']
    assert client.get('/api/attributes/search', query_string={'capability': '联网'}).json['matches'] == []
    again = client.post(f'/api/agent/items/{networked["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': written.json['version'],
        'history_id': written.json['history'][-1]['id'], 'reason': '过期撤销'})
    assert again.status_code == 409


def test_mcp_set_search_and_undo(tmp_path):
    app = create_app_for(tmp_path)
    backend = httpx.WSGITransport(app)
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.MockTransport(backend.handle_request))

    async def workflow():
        server = create_server(inventory)

        async def invoke(tool, **arguments):
            result = await server.call_tool(tool, arguments)
            return json.loads(result[0].text)

        location = await invoke('create_location', name='属性盒', code='ATTR')
        photo = tmp_path / 'board.png'
        photo.write_bytes(png())
        created = await invoke('create_item', photos=[{'path': str(photo)}], location_id=location['result']['id'],
                               reason='原型开发板', fields={'name': 'ESP32', 'model': 'ESP32-DevKitC-32E',
                                                         'category': '开发板与模块/开发板'})
        item_id = created['result']['id']
        body = document()
        saved = await invoke('set_item_attributes', item_id=item_id, document=body, reason='按公开规格补能力')
        assert saved['replayed'] is False
        assert saved['result']['document']['capabilities'][0]['value'] == '联网'
        replayed = await invoke('set_item_attributes', item_id=item_id, document=body, reason='按公开规格补能力')
        assert replayed['replayed'] is True
        assert replayed['result'] == saved['result']
        found = await invoke('search_attributes', capability='联网')
        assert [row['id'] for row in found['matches']] == [item_id]
        undone = await invoke('revert_change', item_id=item_id, history_id=saved['result']['history_id'],
                              reason='撤销属性试写', request_key='attr-undo-1', entity='attributes')
        assert undone['result']['version'] == 0
        assert (await invoke('search_attributes', capability='联网'))['matches'] == []
        detail = await invoke('get_item_attributes', item_id=item_id)
        assert detail['missing'][0]['key'] == 'supply_voltage'

    anyio.run(workflow)
    inventory.close()


def create_app_for(tmp_path):
    from app import create_app
    return create_app(tmp_path / 'data', testing=True)


def png():
    import io
    from PIL import Image
    stream = io.BytesIO()
    Image.new('RGB', (40, 30), 'navy').save(stream, format='PNG')
    return stream.getvalue()
