"""Idle review reads import signals without exposing note bodies."""

import json
import uuid
from datetime import date

import anyio
import httpx
import pytest

from app import create_app
from idle_review import build_report, decision_changes
from inventory_mcp import InventoryClient, create_server
from locations import UNLOCATED

TODAY = date(2026, 10, 9)
H = {'X-Inventory-Client': 'web'}
SECRET = '序列号 SECRET99 送给隐名'


def note(**fields):
    lines = ['---', *[f'{key}: {value}' if value is not None else f'{key}:' for key, value in fields.items()], '---', SECRET]
    return '\n'.join(lines)


def row(name, category, *, frequency=None, purchased=None, price=None, condition='untested', notes='', original=None):
    if original is None:
        original = note(**{'使用频率': frequency, '购买日期': purchased, '购买价格': price})
    return {
        'id': str(uuid.uuid4()),
        'name': name,
        'category': category,
        'condition': condition,
        'notes': notes,
        'original': original,
    }


def test_report_uses_import_signals_and_hides_notes():
    old_phone = row('旧手机', '数码设备/手机与平板', purchased='2017-09-22')
    speaker = row('音箱', '数码设备/音频', purchased='2022-01-01', notes=f'保修\n{SECRET}')
    recent = row('新耳机', '数码设备/音频', purchased='2026-02-04', price='4548')
    often = row('手表', '数码设备/可穿戴', frequency='高', purchased='2022-01-01')
    medium = row('平板', '数码设备/手机与平板', frequency='中', purchased='2021-01-01', price='39.9')
    glue = row('胶水', '电子工具与耗材/耗材', frequency='低', purchased='2025-09-17', price='39.90')
    shirt = row('衬衫', '衣物/上装', frequency='低', purchased='2025-09-05', price='89')
    book = row('书', '书籍与资料/书籍', purchased='2025-05-02', price='不是数字')
    kept = row('旧音箱', '数码设备/音频', purchased='2020-01-01', notes='复盘：2026-10-01 继续留着')
    given = row('旧电脑', '电脑与配件/电脑', frequency='高', purchased='2021-01-01', condition='disposed', notes='送给隐名')
    incoming = row('未到货', '数码设备/音频', purchased='2026-01-29', price='899', condition='incoming')
    marked = row('只写了处置', '衣物/上装', frequency='低', notes='处置：丢掉以外\n处置：丢弃')
    rows = [old_phone, speaker, recent, often, medium, glue, shirt, book, kept, given, incoming, marked]

    report = build_report(rows, today=TODAY)
    encoded = json.dumps(report, ensure_ascii=False)
    assert SECRET not in encoded
    assert '送给隐名' not in encoded
    assert sum(report['excluded'].values()) + len(report['idle']) == len(rows)
    assert report['rules']['last_modified'] == 'ignored'
    assert report['rules']['last_found'] == 'not_recorded'
    assert [(item['name'], item['reason']) for item in report['idle']] == [
        ('旧手机', 'aged_unknown'),
        ('音箱', 'aged_unknown'),
        ('衬衫', 'low_frequency'),
        ('只写了处置', 'low_frequency'),
    ]
    assert report['idle'][0]['age_days'] == (TODAY - date(2017, 9, 22)).days
    assert report['out_of_scope_low'] == [{
        'id': glue['id'], 'name': '胶水', 'category': '电子工具与耗材/耗材', 'frequency': 'low',
        'purchased_on': '2025-09-17', 'age_days': (TODAY - date(2025, 9, 17)).days,
        'price': '39.90', 'why': 'consumable',
    }]
    groups = {group['category']: [item['name'] for item in group['items']] for group in report['duplicates']}
    assert groups['数码设备/手机与平板'] == ['旧手机', '平板']
    assert groups['数码设备/音频'] == ['音箱', '新耳机', '旧音箱']
    assert '电脑与配件/电脑' not in groups
    assert '衣物/上装' not in groups
    assert [item['name'] for item in report['disposed']] == ['旧电脑']
    assert report['reviewed']['kept'] == [{'id': kept['id'], 'name': '旧音箱', 'on': '2026-10-01'}]
    assert report['warnings'] == [{'id': marked['id'], 'name': '只写了处置', 'code': 'disposition_without_disposed'}]
    assert report['coverage'] == {
        'items': 12, 'with_frequency': 6, 'with_purchase_date': 11, 'with_price': 5,
        'missing_price': 6, 'unparsed_price': 1, 'unrecognized_frequency': 0,
    }
    assert report['excluded']['kept'] == 1
    assert report['spend']['total'] == '5615.80'
    assert report['spend']['by_year'][-1]['year'] == '未知'


def test_updated_at_does_not_create_or_clear_an_idle_candidate():
    fresh_edit = row('旧手机', '数码设备/手机与平板', purchased='2017-09-22')
    fresh_edit['updated_at'] = TODAY.isoformat()
    idle = build_report([fresh_edit], today=TODAY)['idle']
    assert idle[0]['reason'] == 'aged_unknown'


def test_decision_lines_preserve_other_notes_and_map_condition():
    sold = decision_changes(f'{SECRET}\n处置：送人', 'untested', decision='卖掉', today=TODAY)
    assert sold == {'notes': f'{SECRET}\n处置：卖掉', 'condition': 'disposed'}
    kept = decision_changes('复盘：2020-01-01 继续留着', 'usable', decision='keep', today=TODAY)
    assert kept == {'notes': '复盘：2026-10-09 继续留着'}
    reused = decision_changes('', 'untested', decision='reuse', today=TODAY, project='旧手机信息屏')
    assert reused == {'notes': '复用：旧手机信息屏'}
    with pytest.raises(ValueError, match='继续留着'):
        decision_changes('', 'disposed', decision='keep', today=TODAY)
    with pytest.raises(ValueError, match='项目名'):
        decision_changes('', 'untested', decision='reuse', today=TODAY, project='太长' * 30)


def test_skill_uses_the_same_decision_lines():
    from pathlib import Path
    skill = Path('.agents/skills/inventory-assistant/SKILL.md').read_text()
    assert decision_changes('', 'untested', decision='keep', today=TODAY)['notes'] in skill
    assert decision_changes('', 'untested', decision='reuse', today=TODAY, project='旧手机信息屏')['notes'] in skill
    for action in ('送人', '卖掉', '丢弃', '处理'):
        assert decision_changes('', 'untested', decision=action, today=TODAY)['notes'] in skill
    assert 'idle_review' in skill


def _insert(app, item):
    with app.app_context():
        conn = app.db()
        conn.execute('''INSERT INTO items(id,name,location_id,quantity,precision,unit,category,model,
                        condition,identity,notes,photos,source,original,created_at,updated_at)
                        VALUES(?,?,?,NULL,'unknown','件',?,'',?,?,?,'[]',?,?,?,?)''',
                     (item['id'], item['name'], UNLOCATED, item['category'], item['condition'], 'pending',
                      item['notes'], item['id'], item['original'], '2026-10-09T00:00:00+00:00', '2026-10-09T00:00:00+00:00'))
        conn.commit()


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / 'data', password='test-password', testing=True)


def test_http_report_requires_auth_and_omits_original(app):
    item = row('旧手机', '数码设备/手机与平板', purchased='2017-09-22', notes='外观正常')
    _insert(app, item)
    anonymous = app.test_client()
    assert anonymous.get('/api/idle-review').status_code == 401
    client = app.test_client()
    assert client.post('/api/login', json={'password': 'test-password'}, headers=H).status_code == 200
    report = client.get('/api/idle-review').json
    assert report['idle'][0]['name'] == '旧手机'
    assert SECRET not in json.dumps(report, ensure_ascii=False)
    listed = client.get('/api/items').json
    assert 'original' not in listed[0]
    assert SECRET not in json.dumps(listed, ensure_ascii=False)
    assert listed[0]['notes'] == '外观正常'


def test_mcp_tool_returns_the_report(app):
    _insert(app, row('旧手机', '数码设备/手机与平板', purchased='2017-09-22'))
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    client = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))
    client.login()

    async def check():
        server = create_server(client)
        result = await server.call_tool('idle_review', {})
        body = json.loads(result[0].text)
        assert body['idle'][0]['name'] == '旧手机'
        assert body['rules']['last_found'] == 'not_recorded'

    anyio.run(check)
    client.close()
