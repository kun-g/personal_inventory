"""Digital holdings with placeholder data only: numbers +86 100 0000 0001–0005, invented amounts.

100 is not a mobile prefix, so no placeholder can reach a real person. Reports
use as_of=2026-10-13 so dates are reproducible.
"""
from datetime import date
import json
import sqlite3

import anyio
import httpx
import pytest

from inventory.context import Context
from inventory.digital import rules
from inventory.digital.rules import charges_between, cycle_anchor, next_charge
from inventory.digital.service import ChangeStatus, CreateHolding, ImportInbox, RecordCharge
from inventory.errors import DomainError
from inventory.operations import apply
from inventory_mcp import InventoryClient, create_server
from manage import main as manage_main
from stock_helpers import make_item
from test_app import H, app, client, location, uid  # noqa: F401

AS_OF = '2026-10-13'
MCP = {**H, 'X-Inventory-Actor': 'mcp'}


def number(tail):
    return f'+86 100 0000 000{tail}'


SAMPLES = [
    dict(name='示例 AI 助手 Plus', group='ai', amount='20', currency='USD', cycle='monthly',
         last_charged_on='2026-10-01', channel='卡尾号 0000', used_by='personal', paid_by='personal'),
    dict(name='示例图床', group='tools_storage', amount=120, cycle='yearly', next_charge_on='2027-03-01',
         used_by='personal', paid_by='unknown', impact='data_loss'),
    dict(name='example-domain.test', kind='domain', group='dev_cloud', amount='150.00', cycle='multi_year',
         cycle_years=2, next_charge_on='2026-10-30', used_by='personal', paid_by='personal'),
    dict(name='示例设计工具团队版', group='design', amount='30.00', currency='USD', cycle='monthly', quantity=2,
         last_charged_on='2026-09-20', used_by='company', paid_by='personal'),
    dict(name='示例视频会员', group='media_reading', amount='25', cycle='monthly', status='cancelled',
         ends_on='2026-10-25', paid_by='personal'),
    dict(name='示例云服务器', kind='server', group='dev_cloud', amount='60', cycle='monthly', status='failed',
         paid_by='personal'),
    dict(name='示例 AI 绘图', group='ai', amount='10', currency='USD', cycle='monthly',
         last_charged_on='2026-10-05', used_by='company', paid_by='company'),
    dict(name='电信主力号', kind='phone', amount='59', cycle='monthly', last_charged_on='2026-10-01',
         paid_by='personal', phone=dict(number=number(1), carrier='电信', purpose='主力号', payment='auto')),
    dict(name='电信副卡', kind='phone', amount='8', cycle='usage', paid_by='personal',
         phone=dict(number=number(2), carrier='电信', purpose='副卡', payment='manual', last_topup_on='2026-09-10')),
    dict(name='联通预付费', kind='phone', amount='5', cycle='usage', paid_by='personal',
         phone=dict(number=number(3), carrier='联通', purpose='预付费', payment='manual', last_topup_on='2026-01-13')),
    dict(name='移动港币卡', kind='phone', amount='50', currency='HKD', cycle='quarterly', paid_by='personal',
         phone=dict(number=number(4), carrier='移动', purpose='港币充值', payment='manual', last_topup_on='2026-09-01')),
    dict(name='已回收号码', kind='phone', cycle='monthly', status='reclaimed', paid_by='personal',
         phone=dict(number=number(5), carrier='电信', purpose='旧号', payment='manual',
                    bound_accounts=['示例银行 App', '支付宝', '示例游戏账号'])),
]


def create(client, headers=H, **fields):
    body = dict(operation_id=uid(), **fields)
    response = client.post('/api/digital/holdings', json=body, headers=headers)
    response.request_json = body
    return response


@pytest.fixture
def seeded(client):
    result = {}
    for sample in SAMPLES:
        response = create(client, **sample)
        assert response.status_code == 201, response.json
        result[sample['name']] = response.json
    return result


def report(client, endpoint, **params):
    response = client.get(f'/api/digital/{endpoint}', query_string={'as_of': AS_OF, **params})
    assert response.status_code == 200, response.json
    return response.json


def test_summary_splits_personal_company_reimbursable_and_ai(client, seeded):
    summary = report(client, 'summary')
    assert summary['approximate'] is True and '粗算' in summary['note'] and summary['base_currency'] == 'CNY'
    # 142 + 10 + 6.25 + 213 + 71 + 59 + 8 + 5 + 50/3*0.91; cancelled, failed and reclaimed are not counted.
    assert summary['monthly_total'] == '529.42'
    assert summary['ai_subtotal'] == '213.00'
    assert summary['by_used_by'] == {'personal': '245.42', 'company': '284.00'}
    assert summary['by_paid_by'] == {'personal': '448.42', 'company': '71.00', 'unknown': '10.00'}
    assert summary['reimbursable']['monthly_total'] == '213.00'
    assert [row['name'] for row in summary['reimbursable']['holdings']] == ['示例设计工具团队版']
    assert summary['by_group']['dev_cloud'] == '6.25' and summary['by_group']['design'] == '213.00'
    assert summary['by_status']['cancelled'] == '25.00' and summary['by_status']['failed'] == '60.00'
    rows = {row['name']: row for row in summary['holdings']}
    assert rows['示例图床']['monthly_amount'] == '10.00'  # Yearly spread over 12 months.
    assert rows['example-domain.test']['monthly_amount'] == '6.25'  # Two years over 24 months.
    assert rows['示例设计工具团队版']['quantity'] == 2 and rows['示例设计工具团队版']['monthly_base'] == '213.00'
    assert rows['移动港币卡']['monthly_amount'] == '16.67' and rows['移动港币卡']['monthly_base'] == '15.17'
    assert summary['unpriced'] == [] and summary['counts'] == {'holdings': 12, 'active': 9}
    assert '电信主力号' in rows and '+86' not in json.dumps(summary)


def test_upcoming_lists_stored_and_inferred_charges_by_date(client, seeded):
    upcoming = report(client, 'upcoming')
    assert upcoming['until'] == '2026-11-12'
    assert [(row['date'], row['holding']['name'], row['inferred']) for row in upcoming['charges']] == [
        ('2026-10-20', '示例设计工具团队版', True),
        ('2026-10-30', 'example-domain.test', False),
        ('2026-11-01', '电信主力号', True),
        ('2026-11-01', '示例 AI 助手 Plus', True),
        ('2026-11-05', '示例 AI 绘图', True),
    ]
    assert upcoming['totals'] == {'CNY': '209.00', 'USD': '60.00'}
    assert upcoming['base_total'] == '635.00'
    shorter = report(client, 'upcoming', days='10')
    assert [row['holding']['name'] for row in shorter['charges']] == ['示例设计工具团队版']


def test_risks_hit_old_prepaid_reclaimed_number_and_critical_renewal(client, seeded):
    risks = report(client, 'risks')
    found = [(row['type'], row['holding']['name']) for row in risks['items']]
    assert found == [
        ('lapse_soon', 'example-domain.test'),
        ('cancelled_ending', '示例视频会员'),
        ('charge_failed', '示例云服务器'),
        ('phone_topup', '联通预付费'),
        ('phone_rebind', '已回收号码'),
    ]
    by_type = {row['type']: row for row in risks['items']}
    assert by_type['lapse_soon']['date'] == '2026-10-30' and by_type['lapse_soon']['days_left'] == 17
    assert '273 天' in by_type['phone_topup']['reason']
    assert by_type['phone_topup']['holding']['phone']['number'] == '••••••••••0003'
    assert by_type['phone_rebind']['bound_accounts'] == ['示例银行 App', '支付宝', '示例游戏账号']
    assert by_type['phone_rebind']['holding']['phone']['number_tail'] == '0005'
    assert '+86' not in json.dumps(risks)
    # The 60-day default is configurable per request; 0002 was topped up 33 days ago.
    tighter = report(client, 'risks', topup_days='30')
    assert {row['holding']['name'] for row in tighter['items'] if row['type'] == 'phone_topup'} == {
        '电信副卡', '联通预付费', '移动港币卡'}


def test_status_changes_drive_phone_and_expiry_risks(client, seeded):
    phone = seeded['电信副卡']
    response = client.post(f"/api/digital/holdings/{phone['id']}/status", headers=H, json=dict(
        operation_id=uid(), version=phone['version'], status='arrears', reason='运营商提示欠费'))
    assert response.status_code == 200, response.json
    domain = seeded['example-domain.test']
    changed = client.put(f"/api/digital/holdings/{domain['id']}", headers=H, json=dict(
        operation_id=uid(), version=domain['version'], reason='续到期前确认到期日',
        changes={'next_charge_on': '2027-10-30', 'ends_on': '2026-10-01'}))
    assert changed.status_code == 200, changed.json
    risks = report(client, 'risks')
    rows = {(row['type'], row['holding']['name']): row for row in risks['items']}
    assert rows[('phone_status', '电信副卡')]['reason'] == '号码欠费'
    assert '已过期 12 天' in rows[('lapse_soon', 'example-domain.test')]['reason']


def test_rebinding_every_account_ends_the_rebind_reminder(app, client, seeded):
    phone = seeded['已回收号码']
    version = phone['version']
    for remaining in (['示例银行 App', '示例游戏账号'], []):
        changed = client.put(f"/api/digital/holdings/{phone['id']}", headers=H, json=dict(
            operation_id=uid(), version=version, reason='已换绑',
            changes={'phone': {'bound_accounts': remaining}}))
        assert changed.status_code == 200, changed.json
        version = changed.json['version']
        rows = [row for row in report(client, 'risks')['items'] if row['type'] == 'phone_rebind']
        assert [row['bound_accounts'] for row in rows] == ([remaining] if remaining else [])
    # The number stays reclaimed and keeps its carrier; only the reminder ends, for MCP as well.
    stored = client.get(f"/api/digital/holdings/{phone['id']}").json
    assert (stored['status'], stored['phone']['carrier'], stored['phone']['bound_accounts']) == ('reclaimed', '电信', [])
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))

    async def check():
        result = await create_server(inventory).call_tool('list_digital_risks', {'as_of': AS_OF})
        content = result[0] if not hasattr(result, 'content') else result.content[0]
        assert json.loads(content.text)['counts']['phone_rebind'] == 0

    anyio.run(check)


def test_lists_and_mcp_reads_mask_numbers_unless_browser_reveals(client, seeded):
    listed = client.get('/api/digital/holdings', query_string={'kind': 'phone'}).json['holdings']
    assert [h['phone']['number'] for h in listed] == [f'••••••••••000{n}' for n in range(1, 6)]
    assert all(h['phone']['number_masked'] for h in listed)
    revealed = client.get('/api/digital/holdings', query_string={'kind': 'phone', 'reveal': '1'}).json['holdings']
    assert revealed[0]['phone']['number'] == '+8610000000001' and not revealed[0]['phone']['number_masked']
    agent = client.get('/api/digital/holdings', query_string={'kind': 'phone', 'reveal': '1'}, headers=MCP)
    assert agent.json['holdings'][0]['phone']['number'] == '••••••••••0001'
    phone = seeded['电信主力号']
    assert '+86' not in json.dumps(phone)  # Create results and receipts are masked too.
    detail = client.get(f"/api/digital/holdings/{phone['id']}", query_string={'reveal': 'true'}).json
    assert detail['phone']['number'] == '+8610000000001'
    assert client.get(f"/api/digital/holdings/{phone['id']}").json['phone']['number'] == '••••••••••0001'


def test_mcp_exposes_only_read_tools_and_masks_numbers(app, client, seeded):
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))

    async def workflow():
        server = create_server(inventory)
        tools = {tool.name: tool for tool in await server.list_tools() if 'digital' in tool.name}
        assert set(tools) == {'get_digital_summary', 'list_digital_upcoming', 'list_digital_risks',
                              'find_similar_digital_holdings'}
        assert all(tool.annotations.readOnlyHint for tool in tools.values())

        async def invoke(tool, **arguments):
            result = await server.call_tool(tool, arguments)
            content = result[0] if not hasattr(result, 'content') else result.content[0]
            assert not getattr(result, 'isError', False), content
            return json.loads(content.text)

        summary = await invoke('get_digital_summary', as_of=AS_OF)
        assert summary['monthly_total'] == '529.42'
        upcoming = await invoke('list_digital_upcoming', days=10, as_of=AS_OF)
        assert len(upcoming['charges']) == 1
        risks = await invoke('list_digital_risks', as_of=AS_OF, topup_days=60)
        assert risks['counts']['phone_rebind'] == 1
        similar = await invoke('find_similar_digital_holdings', name='AI 助手', group='AI')
        assert similar['has_similar'] and similar['matches'][0]['holding']['name'] == '示例 AI 助手 Plus'
        for payload in (summary, upcoming, risks, similar):
            assert '+86' not in json.dumps(payload) and '10000000001' not in json.dumps(payload)
        phones = await invoke('find_similar_digital_holdings', keyword='号码')
        assert phones['matches'][0]['holding']['phone']['number'] == '••••••••••0005'

    anyio.run(workflow)
    inventory.close()


def test_similar_answers_whether_a_comparable_subscription_exists(client, seeded):
    found = report(client, 'similar', name='AI 助手')
    assert found['matches'][0]['reasons'] == ['名称相近']
    grouped = report(client, 'similar', group='影音阅读')
    assert [(m['holding']['name'], m['holding']['status']) for m in grouped['matches']] == [('示例视频会员', 'cancelled')]
    keyword = report(client, 'similar', name='示例 AI 绘图', keyword='ai')
    assert keyword['matches'][0]['reasons'] == ['同名', '关键词'] and keyword['matches'][0]['score'] == 4
    assert report(client, 'similar', name='完全不同')['has_similar'] is False
    assert client.get('/api/digital/similar', query_string={'group': '未知分组'}).json['code'] == 'invalid'


def test_charge_updates_last_charge_and_monthly_history(client, seeded):
    holding = seeded['示例 AI 助手 Plus']
    for charged_on, amount in [('2026-10-28', '23.50'), ('2026-09-28', '20')]:
        response = client.post(f"/api/digital/holdings/{holding['id']}/charges", headers=H, json=dict(
            operation_id=uid(), charged_on=charged_on, amount=amount, source='示例收据.pdf'))
        assert response.status_code == 201, response.json
    detail = client.get(f"/api/digital/holdings/{holding['id']}", query_string={'as_of': AS_OF}).json
    assert detail['last_charged_on'] == '2026-10-28' and detail['next_charge_on'] is None
    assert detail['next_charge_inferred_on'] == '2026-11-28' and detail['next_charge_is_inferred'] is True
    assert [(m['month'], m['totals']) for m in detail['monthly_charges']] == [
        ('2026-10', {'USD': '23.50'}), ('2026-09', {'USD': '20.00'})]
    assert [c['charged_on'] for c in detail['charges']] == ['2026-10-28', '2026-09-28']


def test_stored_next_charge_on_or_before_a_new_charge_is_inferred_again(client, seeded):
    domain = seeded['example-domain.test']
    response = client.post(f"/api/digital/holdings/{domain['id']}/charges", headers=H, json=dict(
        operation_id=uid(), charged_on='2026-10-30', amount='150', currency='cny'))
    assert response.status_code == 201
    holding = response.json['holding']
    assert holding['last_charged_on'] == '2026-10-30' and holding['version'] == domain['version'] + 1
    detail = client.get(f"/api/digital/holdings/{domain['id']}", query_string={'as_of': AS_OF}).json
    assert detail['next_charge_on'] is None
    assert detail['next_charge_inferred_on'] == '2028-10-30' and detail['next_charge_is_inferred'] is True


def test_upcoming_never_lists_a_past_saved_date(client, seeded):
    """Usage and one-time holdings are never rolled forward, so a past saved date must be dropped."""
    before = report(client, 'upcoming')
    for cycle in ('usage', 'one_time'):
        assert create(client, name=f'示例过期{cycle}', amount='99', cycle=cycle, next_charge_on='2026-09-01').status_code == 201
    assert create(client, name='示例按量下月', amount='12', cycle='usage', next_charge_on='2026-10-20').status_code == 201
    after = report(client, 'upcoming')
    rows = [(row['date'], row['holding']['name'], row['inferred']) for row in after['charges']]
    assert ('2026-10-20', '示例按量下月', False) in rows
    assert all(row['date'] >= AS_OF for row in after['charges']) and len(rows) == len(before['charges']) + 1
    assert after['base_total'] == '647.00' and after['totals']['CNY'] == '221.00'


def test_upcoming_names_active_holdings_whose_charge_day_is_unknown(client, seeded):
    """Issue #138: monthly holdings without any date never show up ahead, so the page has to say so."""
    assert report(client, 'upcoming')['undated'] == []  # Manual top-up 移动港币卡 is followed in risks instead.
    for fields in (dict(name='示例 AI 助手 Pro', group='ai', amount='200', currency='USD', cycle='monthly'),
                   dict(name='示例编程助手', group='ai', amount='100', cycle='monthly'),
                   dict(name='示例年付网盘', amount='120', cycle='yearly'),
                   dict(name='示例备用线路', kind='phone', cycle='monthly', phone=dict(payment='auto')),
                   dict(name='示例按量接口', amount='30', cycle='usage'),
                   dict(name='示例一次性买断', amount='300', cycle='one_time'),
                   dict(name='示例已停订阅', amount='50', cycle='monthly', status='stopped'),
                   dict(name='示例手动充值卡', kind='phone', cycle='monthly', phone=dict(payment='manual'))):
        assert create(client, **fields).status_code == 201
    before = report(client, 'upcoming')
    assert [(row['name'], row['monthly_base']) for row in before['undated']] == [
        ('示例 AI 助手 Pro', '1420.00'), ('示例编程助手', '100.00'), ('示例年付网盘', '10.00'), ('示例备用线路', None)]
    assert before['undated_monthly_total'] == '1530.00'
    assert {row['holding']['name'] for row in before['charges']}.isdisjoint(row['name'] for row in before['undated'])
    # Filling in a charge day moves it into the charges ahead.
    pro = next(h for h in client.get('/api/digital/holdings').json['holdings'] if h['name'] == '示例 AI 助手 Pro')
    changed = client.put(f"/api/digital/holdings/{pro['id']}", headers=H, json=dict(
        operation_id=uid(), version=pro['version'], reason='补扣费日', changes={'next_charge_on': '2026-10-21'}))
    assert changed.status_code == 200, changed.json
    after = report(client, 'upcoming')
    assert [row['name'] for row in after['undated']] == ['示例编程助手', '示例年付网盘', '示例备用线路']
    assert after['undated_monthly_total'] == '110.00'
    assert ('2026-10-21', '示例 AI 助手 Pro') in [(row['date'], row['holding']['name']) for row in after['charges']]


def test_a_phone_line_can_be_recorded_before_its_number(app, client, seeded):
    """Issue #138: no number yet; masking, the one-number-one-line rule and the risk list still hold."""
    blank = create(client, name='示例备用线路', kind='phone', cycle='monthly')
    assert blank.status_code == 201, blank.json
    line = blank.json
    assert (line['cycle'], line['impact'], line['amount']) == ('monthly', 'taken_back', None)
    assert line['phone'] == {'number': None, 'number_masked': False, 'number_tail': None, 'carrier': '', 'purpose': '',
                             'payment': 'auto', 'last_topup_on': None, 'bound_accounts': []}
    second = create(client, name='示例流量卡', kind='号码', cycle='月', phone=dict(number=' ', carrier='移动', payment='manual'))
    assert second.status_code == 201, second.json  # Two lines without numbers do not clash.
    revealed = client.get(f"/api/digital/holdings/{line['id']}", query_string={'reveal': '1'}).json
    assert revealed['phone']['number'] is None
    risks = report(client, 'risks')
    missing = [(row['holding']['name'], row['label']) for row in risks['items'] if row['type'] == 'phone_number_missing']
    assert missing == [('示例备用线路', '号码待补'), ('示例流量卡', '号码待补')]
    assert risks['counts']['phone_number_missing'] == 2
    assert [row['type'] for row in risks['items']][-2:] == ['phone_number_missing'] * 2

    taken = client.put(f"/api/digital/holdings/{line['id']}", headers=H, json=dict(
        operation_id=uid(), version=line['version'], reason='补号码', changes={'phone': {'number': number(1)}}))
    assert taken.status_code == 409 and taken.json['code'] == 'id_taken'
    filled = client.put(f"/api/digital/holdings/{line['id']}", headers=H, json=dict(
        operation_id=uid(), version=line['version'], reason='补号码',
        changes={'phone': {'number': '+86 100 0000 0006', 'carrier': '电信'}}))
    assert filled.status_code == 200, filled.json
    assert filled.json['phone']['number'] == '••••••••••0006' and filled.json['phone']['carrier'] == '电信'
    names = [row['holding']['name'] for row in report(client, 'risks')['items'] if row['type'] == 'phone_number_missing']
    assert names == ['示例流量卡']
    # A saved number is only replaced, never cleared, and a phone line keeps its phone data.
    version = filled.json['version']
    for changes, field in (({'phone': {'number': ''}}, 'phone.number'), ({'phone': None}, 'phone')):
        refused = client.put(f"/api/digital/holdings/{line['id']}", headers=H, json=dict(
            operation_id=uid(), version=version, reason='清空', changes=changes))
        assert refused.status_code == 400 and refused.json['details']['field'] == field, refused.json
    kept = client.get(f"/api/digital/holdings/{line['id']}").json['phone']
    assert (kept['number_tail'], kept['carrier']) == ('0006', '电信')
    # A line that is no longer held is not nagged about its number.
    flow = second.json
    stopped = client.post(f"/api/digital/holdings/{flow['id']}/status", headers=H, json=dict(
        operation_id=uid(), version=flow['version'], status='reclaimed', reason='已回收'))
    assert stopped.status_code == 200, stopped.json
    assert report(client, 'risks')['counts']['phone_number_missing'] == 0
    # The placeholder that keeps the line's phone row stays inside the store.
    with app.app_context():
        rows = app.db().execute('SELECT after_json FROM digital_history WHERE holding_id IN (?, ?)',
                                (line['id'], flow['id'])).fetchall()
        assert rows and not any('pending:' in row[0] for row in rows)
    listed = client.get('/api/digital/holdings', query_string={'reveal': '1'}).json
    assert 'pending:' not in json.dumps(listed) and 'pending:' not in json.dumps(report(client, 'risks'))


def cycle_holding(cycle='monthly', last=None, nxt=None, anchor=None, years=None):
    holding = {'status': 'active', 'cycle': cycle, 'cycle_years': years, 'last_charged_on': last,
               'next_charge_on': nxt, 'cycle_anchor_on': None}
    holding['cycle_anchor_on'] = anchor or cycle_anchor(holding)
    return holding


def dates(holding, start, end):
    return [(day.isoformat(), inferred) for day, inferred in
            charges_between(holding, date.fromisoformat(start), date.fromisoformat(end))]


def test_month_ends_follow_the_anchor_day_without_drifting():
    monthly = cycle_holding(last='2026-01-31')
    assert dates(monthly, '2026-02-01', '2026-06-01') == [
        ('2026-02-28', True), ('2026-03-31', True), ('2026-04-30', True), ('2026-05-31', True)]
    # After the 2-28 charge the anchor still says 31, so the next inferred date is 3-31.
    charged = dict(monthly, last_charged_on='2026-02-28')
    assert cycle_anchor(charged, monthly['cycle_anchor_on'], ['2026-02-28']) == '2026-01-31'
    assert next_charge(charged, date(2026, 3, 1)) == (date(2026, 3, 31), True)
    quarterly = cycle_holding('quarterly', last='2026-11-30')
    assert dates(quarterly, '2026-12-01', '2027-09-01') == [
        ('2027-02-28', True), ('2027-05-30', True), ('2027-08-30', True)]
    leap = cycle_holding('yearly', last='2024-02-29')
    assert next_charge(leap, date(2025, 1, 1)) == (date(2025, 2, 28), True)
    assert next_charge(dict(leap, last_charged_on='2025-02-28'), date(2027, 3, 1)) == (date(2028, 2, 29), True)
    two_years = cycle_holding('multi_year', nxt='2026-02-28', anchor='2024-02-29', years=2)
    assert next_charge(two_years, date(2026, 3, 1)) == (date(2028, 2, 29), True)


def test_cycle_anchor_moves_only_when_the_billing_day_changes():
    holding = cycle_holding(last='2026-01-31')
    assert cycle_anchor(dict(holding, next_charge_on='2026-04-30'), '2026-01-31') == '2026-01-31'
    moved = dict(holding, last_charged_on='2026-02-28', next_charge_on='2026-03-15')
    assert cycle_anchor(moved, '2026-01-31') == '2026-03-15'
    # A backfilled older charge does not move the anchor; a new off-cycle charge does.
    assert cycle_anchor(holding, '2026-01-31', ['2025-12-15']) == '2026-01-31'
    assert cycle_anchor(dict(holding, last_charged_on='2026-02-10'), '2026-01-31', ['2026-02-10']) == '2026-02-10'
    # Monthly 2025-03-31 reaches 2026-01-31, a yearly cycle does not: changing the cycle re-anchors.
    assert cycle_anchor(holding, '2025-03-31') == '2025-03-31'
    assert cycle_anchor(dict(holding, cycle='yearly'), '2025-03-31') == '2026-01-31'


def test_only_the_latest_date_decides_whether_the_anchor_moves():
    """Issue #135: an off-cycle charge earlier in the same batch no longer replaces a month-end anchor."""
    batch = cycle_holding(last='2026-01-31')
    assert batch['cycle_anchor_on'] == '2026-01-31'
    batch['last_charged_on'] = '2026-09-30'
    for extra in ('2026-05-03', '2026-05-15'):
        assert cycle_anchor(batch, '2026-01-31', [extra, '2026-09-30']) == '2026-01-31'
    assert cycle_anchor(batch, '2026-01-31', ['2026-09-30']) == '2026-01-31'
    assert next_charge(batch, date(2026, 10, 1)) == (date(2026, 10, 31), True)
    # A new holding picks its anchor from the whole history, then the latest date is checked as usual.
    fresh = {**batch, 'cycle_anchor_on': None}
    assert cycle_anchor(dict(fresh, last_charged_on='2026-09-30', next_charge_on='2026-10-31')) == '2026-10-31'
    assert cycle_anchor(fresh, charges=['2026-01-31', '2026-05-15', '2026-09-30']) == '2026-01-31'
    assert cycle_anchor(dict(fresh, last_charged_on='2026-09-20'),
                        charges=['2026-01-31', '2026-05-15', '2026-09-20']) == '2026-09-20'


def first_anchor(cycle, charges, years=None):
    """The anchor a new holding gets from its charge history, as the import computes it."""
    holding = {'cycle': cycle, 'cycle_years': years, 'last_charged_on': max(charges), 'next_charge_on': None}
    return cycle_anchor(holding, charges=charges)


def test_a_new_holdings_anchor_comes_from_exact_matches_then_same_day_then_larger_day():
    """Direct calls on the rule the import uses: order and repeats do not matter, ties prefer same-day matches."""
    assert first_anchor('monthly', ['2026-09-30', '2026-03-31', '2026-03-01', '2026-03-31', '2026-09-30']) == '2026-03-31'
    # A real 28th opened in February: 2-28 and 3-28 match on the same day, the late 4-30 only by truncation.
    assert first_anchor('monthly', ['2027-02-28', '2027-03-28', '2027-04-30']) == '2027-03-28'
    assert first_anchor('monthly', ['2027-02-28', '2027-03-31', '2027-04-30']) == '2027-03-31'
    # Two charges cannot tell a 28th charged 3 days late from a 31st clipped by February: the larger month end wins.
    assert first_anchor('monthly', ['2027-02-28', '2027-03-31']) == '2027-03-31'
    assert first_anchor('monthly', ['2027-02-28', '2027-04-30']) == '2027-04-30'
    # Nothing matches: the larger day wins, and 9-02 stays with it because it is within 3 days of 8-30.
    assert first_anchor('monthly', ['2026-03-30', '2026-09-02']) == '2026-03-30'
    assert next_charge(cycle_holding(last='2026-09-02', anchor='2026-03-30'), date(2026, 9, 3)) == (date(2026, 9, 30), True)
    # Quarterly month ends, and the same history with a first charge two days late.
    assert first_anchor('quarterly', ['2026-11-30', '2027-02-28', '2027-05-31']) == '2027-05-31'
    late_first = first_anchor('quarterly', ['2026-12-02', '2027-02-28', '2027-05-31', '2027-08-31'])
    assert late_first == '2027-08-31'
    assert next_charge(cycle_holding('quarterly', last='2027-08-31', anchor=late_first),
                       date(2027, 9, 1)) == (date(2027, 11, 30), True)
    # Two-year renewals around a leap day: 2-29 matches 2-29 on the same day and beats the clipped 2-28.
    assert first_anchor('multi_year', ['2024-02-29', '2026-02-28', '2028-02-29'], years=2) == '2028-02-29'


@pytest.mark.parametrize('cycle, years, anchor, kept, moved', [
    ('quarterly', None, '2023-11-30', ('2024-02-26', '2024-03-03'), ('2024-02-25', '2024-03-04')),
    ('yearly', None, '2024-02-29', ('2025-02-25', '2025-03-01', '2025-03-03'), ('2025-02-24', '2025-03-04')),
    ('multi_year', 2, '2024-02-29', ('2026-02-25', '2026-03-03'), ('2026-02-24', '2026-03-04')),
    ('multi_year', 4, '2024-02-29', ('2028-02-26', '2028-03-03'), ('2028-02-25', '2028-03-04')),
])
def test_leap_day_tolerance_boundaries_for_longer_cycles(cycle, years, anchor, kept, moved):
    """Quarterly 11-30 lands on 2024-02-29; yearly and N-year 2-29 lands on 2-28 or 2-29; ±3 days keeps it."""
    holding = cycle_holding(cycle, last=anchor, years=years)
    for day in kept:
        assert cycle_anchor(dict(holding, last_charged_on=day), anchor) == anchor
    for day in moved:
        assert cycle_anchor(dict(holding, last_charged_on=day), anchor) == day


def test_charges_within_the_tolerance_keep_the_anchor():
    """±3 days from config: a late or early charge is still that cycle's charge; 4 days means the day changed."""
    month_end = cycle_holding(last='2026-01-31')
    # The 2-28 charge slipped past a weekend to 3-01; 3-03 is the last day that still counts.
    for late in ('2026-03-01', '2026-03-03'):
        assert cycle_anchor(dict(month_end, last_charged_on=late), '2026-01-31', [late]) == '2026-01-31'
    assert cycle_anchor(dict(month_end, last_charged_on='2026-03-04'), '2026-01-31', ['2026-03-04']) == '2026-03-04'
    assert next_charge(dict(month_end, last_charged_on='2026-03-01'), date(2026, 3, 2)) == (date(2026, 3, 31), True)
    # Three days early keeps the anchor and pays the 2-15 date, so the next one is 3-15; four days early moves it.
    mid = cycle_holding(last='2026-01-15')
    assert cycle_anchor(dict(mid, last_charged_on='2026-02-12'), '2026-01-15', ['2026-02-12']) == '2026-01-15'
    assert cycle_anchor(dict(mid, last_charged_on='2026-02-11'), '2026-01-15', ['2026-02-11']) == '2026-02-11'
    assert next_charge(dict(mid, last_charged_on='2026-02-12'), date(2026, 2, 13)) == (date(2026, 3, 15), True)
    # A saved next date two days late stands for the 2-28 charge; later dates still follow the 31st.
    saved = dict(month_end, next_charge_on='2026-03-02')
    assert cycle_anchor(saved, '2026-01-31') == '2026-01-31'
    assert dates(saved, '2026-03-01', '2026-05-31') == [
        ('2026-03-02', False), ('2026-03-31', True), ('2026-04-30', True), ('2026-05-31', True)]
    # Month ends get no exception once the anchor exists: a 28th subscription anchored on 2-28 keeps the 28th
    # when charged 3 days late on 3-31, 2 days late on 4-30 or 1 day late on a leap 2-29.
    february = cycle_holding(last='2027-02-28')
    for late in ('2027-03-31', '2027-04-30', '2028-02-29'):
        assert cycle_anchor(dict(february, last_charged_on=late), '2027-02-28') == '2027-02-28'
    assert next_charge(dict(february, last_charged_on='2027-04-30'), date(2027, 5, 1)) == (date(2027, 5, 28), True)
    yearly = cycle_holding('yearly', last='2027-02-28')
    assert cycle_anchor(dict(yearly, last_charged_on='2028-02-29'), '2027-02-28') == '2027-02-28'
    assert cycle_anchor(dict(february, last_charged_on='2027-05-31'), '2027-04-30') == '2027-04-30'
    assert cycle_anchor(dict(february, last_charged_on='2026-03-31'), '2026-01-28') == '2026-01-28'
    # Yearly and leap days use the same tolerance.
    leap = cycle_holding('yearly', last='2024-02-29')
    assert cycle_anchor(dict(leap, last_charged_on='2025-03-03'), '2024-02-29') == '2024-02-29'
    assert cycle_anchor(dict(leap, last_charged_on='2025-03-04'), '2024-02-29') == '2025-03-04'


def test_next_charge_skips_a_cycle_date_only_when_a_charge_paid_it_early():
    third = cycle_holding(last='2026-01-03')
    for last in ('2026-09-03', '2026-09-06'):  # On time, and 3 days late for 9-03.
        assert next_charge(dict(third, last_charged_on=last), date(2026, 9, 29)) == (date(2026, 10, 3), True)
    # 9-30 is 3 days before 10-03, so it paid that date early.
    assert next_charge(dict(third, last_charged_on='2026-09-30'), date(2026, 10, 1)) == (date(2026, 11, 3), True)
    # Anchored on the 30th (not a month end in January), a 9-30 charge does not push 10-30 back.
    thirtieth = cycle_holding(last='2026-01-30')
    assert next_charge(dict(thirtieth, last_charged_on='2026-09-30'), date(2026, 10, 1)) == (date(2026, 10, 30), True)


def test_anchor_tolerance_comes_only_from_the_committed_config(tmp_path, monkeypatch):
    committed = json.loads(rules.CONFIG_PATH.read_text(encoding='utf-8'))
    assert committed['anchor_tolerance_days'] == 3 == rules.anchor_tolerance()
    late = dict(cycle_holding(last='2026-01-31'), last_charged_on='2026-03-01')
    assert cycle_anchor(late, '2026-01-31') == '2026-01-31'

    def committed_as(name, tolerance):
        path = tmp_path / name
        path.write_text(json.dumps(dict(committed, anchor_tolerance_days=tolerance)), encoding='utf-8')
        monkeypatch.setattr(rules, 'CONFIG_PATH', path)

    committed_as('exact.json', 0)
    assert cycle_anchor(late, '2026-01-31') == '2026-03-01'
    committed_as('too-wide.json', 8)
    with pytest.raises(DomainError):
        rules.anchor_tolerance()
    monkeypatch.undo()
    # The data directory may override rates, not the tolerance that stored anchors depend on.
    (tmp_path / 'digital-config.json').write_text(json.dumps({'anchor_tolerance_days': 7}), encoding='utf-8')
    with pytest.raises(DomainError) as rejected:
        rules.load_config(tmp_path)
    assert 'anchor_tolerance_days' in rejected.value.message


def test_month_end_anchor_survives_recorded_charges_over_http(client):
    created = create(client, name='示例月末订阅', amount='9.90', cycle='monthly', last_charged_on='2026-01-31')
    assert created.status_code == 201 and created.json['cycle_anchor_on'] == '2026-01-31'
    path = f"/api/digital/holdings/{created.json['id']}"
    charged = client.post(path + '/charges', headers=H, json=dict(operation_id=uid(), charged_on='2026-02-28', amount='9.90'))
    assert charged.status_code == 201
    detail = client.get(path, query_string={'as_of': '2026-03-01'}).json
    assert detail['last_charged_on'] == '2026-02-28' and detail['cycle_anchor_on'] == '2026-01-31'
    assert detail['next_charge_on'] is None and detail['next_charge_inferred_on'] == '2026-03-31'


def test_recorded_charges_keep_the_anchor_when_backfilled_late_or_early_over_http(client):
    """Issue #135 over HTTP: backfilled and slightly late or early charges keep the billing day."""
    def charge(holding, charged_on):
        response = client.post(f"/api/digital/holdings/{holding['id']}/charges", headers=H, json=dict(
            operation_id=uid(), charged_on=charged_on, amount='9.90'))
        assert response.status_code == 201, response.json
        return response.json['holding']

    def inferred(holding, as_of):
        return client.get(f"/api/digital/holdings/{holding['id']}", query_string={'as_of': as_of}).json

    month_end = create(client, name='示例月末订阅', amount='9.90', cycle='monthly', last_charged_on='2026-01-31').json
    # September first, then the May charges backfilled in between: the anchor stays on the 31st.
    for charged_on in ('2026-09-30', '2026-05-03', '2026-05-15'):
        assert charge(month_end, charged_on)['cycle_anchor_on'] == '2026-01-31'
    assert inferred(month_end, '2026-10-01')['next_charge_inferred_on'] == '2026-10-31'
    # The 10-31 charge slips to 11-02, two days late: same billing day, so the next one is 11-30.
    assert charge(month_end, '2026-11-02')['cycle_anchor_on'] == '2026-01-31'
    assert inferred(month_end, '2026-11-03')['next_charge_inferred_on'] == '2026-11-30'
    # Four days late means the billing day really changed.
    assert charge(month_end, '2026-12-04')['cycle_anchor_on'] == '2026-12-04'
    assert inferred(month_end, '2026-12-05')['next_charge_inferred_on'] == '2027-01-04'

    # First seen on 2-28: 3-31 is within 3 days of 3-28, so the anchor stays on the 28th and the reminder
    # comes early, never late. A real 28th subscription charged 2 days late on 4-30 keeps the 28th too.
    february = create(client, name='示例二月开通', amount='9.90', cycle='monthly', last_charged_on='2026-02-28').json
    assert charge(february, '2026-03-31')['cycle_anchor_on'] == '2026-02-28'
    assert inferred(february, '2026-04-01')['next_charge_inferred_on'] == '2026-04-28'
    assert charge(february, '2026-04-30')['cycle_anchor_on'] == '2026-02-28'
    assert inferred(february, '2026-05-01')['next_charge_inferred_on'] == '2026-05-28'

    # Paid two days before the saved 11-30: that date is paid, and the next one is 12-31.
    early = create(client, name='示例提前扣费', amount='5', cycle='monthly', last_charged_on='2026-10-31',
                   next_charge_on='2026-11-30').json
    paid = charge(early, '2026-11-28')
    assert paid['cycle_anchor_on'] == '2026-10-31' and paid['next_charge_on'] is None
    assert inferred(early, '2026-11-29')['next_charge_inferred_on'] == '2026-12-31'
    # Usage and one-time holdings are never inferred, so a typed next date after the charge is kept.
    for cycle in ('usage', 'one_time'):
        typed = create(client, name=f'示例手填 {cycle}', amount='12', cycle=cycle, next_charge_on='2026-11-05').json
        assert charge(typed, '2026-11-02')['next_charge_on'] == '2026-11-05'
        assert charge(typed, '2026-11-05')['next_charge_on'] is None


def test_saved_next_charge_is_never_replaced_by_the_inferred_date(client, seeded):
    holding = seeded['示例 AI 助手 Plus']
    assert holding['next_charge_on'] is None
    listed = next(h for h in client.get('/api/digital/holdings', query_string={'as_of': AS_OF}).json['holdings']
                  if h['id'] == holding['id'])
    assert listed['next_charge_on'] is None
    assert listed['next_charge_inferred_on'] == '2026-11-01' and listed['next_charge_is_inferred'] is True
    changed = client.put(f"/api/digital/holdings/{holding['id']}", headers=H, json=dict(
        operation_id=uid(), version=holding['version'], reason='补备注', changes={'notes': '个人用'}))
    assert changed.status_code == 200 and changed.json['next_charge_on'] is None
    stored = client.get(f"/api/digital/holdings/{holding['id']}", query_string={'as_of': AS_OF}).json
    assert stored['next_charge_on'] is None and stored['next_charge_inferred_on'] == '2026-11-01'
    # A saved future date is shown as saved, with no inferred value beside it.
    domain = client.get(f"/api/digital/holdings/{seeded['example-domain.test']['id']}",
                        query_string={'as_of': AS_OF}).json
    assert domain['next_charge_on'] == '2026-10-30'
    assert domain['next_charge_inferred_on'] is None and domain['next_charge_is_inferred'] is False
    # Writing the read-only inferred field back is rejected instead of being stored.
    rejected = client.put(f"/api/digital/holdings/{holding['id']}", headers=H, json=dict(
        operation_id=uid(), version=changed.json['version'], reason='整体回写',
        changes={'next_charge_inferred_on': '2026-11-01'}))
    assert rejected.status_code == 400 and rejected.json['details']['field'] == 'next_charge_inferred_on'


def test_resuming_a_cancelled_holding_clears_its_end_date(client):
    domain = create(client, name='example-resume.test', kind='domain', group='dev_cloud', amount='80',
                    cycle='yearly', next_charge_on='2027-06-01').json
    path = f"/api/digital/holdings/{domain['id']}/status"
    cancelled = client.post(path, headers=H, json=dict(operation_id=uid(), version=domain['version'],
                                                       status='cancelled', ends_on='2026-10-01', reason='不续了'))
    assert cancelled.json['ends_on'] == '2026-10-01'
    resumed = client.post(path, headers=H, json=dict(operation_id=uid(), version=cancelled.json['version'],
                                                     status='active', reason='又续上了'))
    assert resumed.status_code == 200 and resumed.json['status'] == 'active' and resumed.json['ends_on'] is None
    risks = report(client, 'risks')
    assert not [row for row in risks['items'] if row['holding']['id'] == domain['id']]
    # An explicit ends_on is kept, for example the new registration expiry.
    again = client.post(path, headers=H, json=dict(operation_id=uid(), version=resumed.json['version'],
                                                   status='cancelled', ends_on='2026-10-20', reason='再停'))
    kept = client.post(path, headers=H, json=dict(operation_id=uid(), version=again.json['version'],
                                                  status='在扣', ends_on='2028-06-01', reason='续两年'))
    assert kept.json['status'] == 'active' and kept.json['ends_on'] == '2028-06-01'
    # Other transitions keep the saved date; it is an expiry there, not a cancellation day.
    failed = client.post(path, headers=H, json=dict(operation_id=uid(), version=kept.json['version'],
                                                    status='failed', reason='扣款失败'))
    restored = client.post(path, headers=H, json=dict(operation_id=uid(), version=failed.json['version'],
                                                      status='active', reason='换卡'))
    assert restored.json['ends_on'] == '2028-06-01'


def test_cancel_keeps_the_record_and_requires_the_last_day(client, seeded):
    holding = seeded['示例图床']
    path = f"/api/digital/holdings/{holding['id']}/status"
    missing = client.post(path, headers=H, json=dict(operation_id=uid(), version=holding['version'],
                                                      status='cancelled', reason='不用了'))
    assert missing.status_code == 400 and missing.json['details']['field'] == 'ends_on'
    body = dict(operation_id=uid(), version=holding['version'], status='已取消', ends_on='2027-03-01', reason='不用了')
    cancelled = client.post(path, headers=H, json=body)
    assert cancelled.status_code == 200, cancelled.json
    assert cancelled.json['status'] == 'cancelled' and cancelled.json['ends_on'] == '2027-03-01'
    replay = client.post(path, headers=H, json=body)
    assert replay.headers['X-Inventory-Replayed'] == 'true' and replay.json == cancelled.json
    stale = client.post(path, headers=H, json=dict(body, operation_id=uid()))
    assert stale.status_code == 409 and stale.json['code'] == 'version_conflict'
    assert client.get(f"/api/digital/holdings/{holding['id']}").json['status'] == 'cancelled'
    blocked = client.put(f"/api/digital/holdings/{holding['id']}", headers=H, json=dict(
        operation_id=uid(), version=cancelled.json['version'], reason='改状态', changes={'status': 'active'}))
    assert blocked.status_code == 400 and blocked.json['details']['field'] == 'status'


@pytest.mark.parametrize('fields,field', [
    (dict(amount='浮动 20–98'), 'amount'),
    (dict(currency='美元'), 'currency'),
    (dict(cycle='weekly'), 'cycle'),
    (dict(cycle='multi_year'), 'cycle_years'),
    (dict(channel='0000 0000 0000 0000'), 'channel'),
    (dict(status='arrears'), 'status'),
    (dict(cycle=None), 'cycle'),
    (dict(kind='phone', cycle=None), 'cycle'),  # Quick create sends monthly; the API still needs a cycle.
    (dict(phone=dict(carrier='电信')), 'phone'),
    (dict(kind='phone', phone=dict(number='abc')), 'phone.number'),
    (dict(kind='phone', phone=dict(number='1000001')), 'phone.number'),
    (dict(evidence=[dict(file='mail.eml', body='原文')]), 'evidence'),
    (dict(last_charged_on='2026/10/01'), 'last_charged_on'),
])
def test_invalid_fields_are_rejected_with_the_field(client, fields, field):
    response = create(client, **{'name': '测试订阅', 'cycle': 'monthly', **fields})
    assert response.status_code == 400, response.json
    assert response.json['details']['field'] == field


@pytest.mark.parametrize('raw,stored', [
    ('+86 100 0000 0003', '+8610000000003'),
    ('100-0000-0004', '+8610000000004'),
    ('+852 1000 0001', '+85210000001'),
    ('00852 1000 0002', '+85210000002'),
])
def test_phone_numbers_accept_international_and_placeholder_ranges(client, raw, stored):
    response = create(client, name='测试号码', kind='号码', cycle='月', phone=dict(number=raw, payment='手动充值'))
    assert response.status_code == 201, response.json
    assert response.json['kind'] == 'phone' and response.json['phone']['payment'] == 'manual'
    detail = client.get(f"/api/digital/holdings/{response.json['id']}", query_string={'reveal': '1'}).json
    assert detail['phone']['number'] == stored
    again = create(client, name='重复号码', kind='phone', cycle='monthly', phone=dict(number=stored))
    assert again.status_code == 409 and again.json['code'] == 'id_taken'


def test_optional_physical_item_link(client, location):
    item = make_item(client, location, name='示例笔记本电脑')
    linked = create(client, name='示例延保', group='other', amount='999', cycle='yearly', item_id=item['id'],
                    impact='irreplaceable')
    assert linked.status_code == 201, linked.json
    detail = client.get(f"/api/digital/holdings/{linked.json['id']}").json
    assert detail['item'] == {'id': item['id'], 'name': '示例笔记本电脑'}
    missing = create(client, name='示例延保 2', cycle='yearly', item_id=uid())
    assert missing.status_code == 400 and missing.json['details']['field'] == 'item_id'


def test_commands_run_through_apply_with_receipts(app):
    with app.app_context():
        ctx = Context(app.db(), actor='cli')
        operation = uid()
        created = apply(ctx, CreateHolding({'name': '命令测试', 'cycle': 'monthly', 'amount': '1', 'operation_id': operation}))
        assert created.status == 201 and not created.replayed
        replay = apply(ctx, CreateHolding({'name': '命令测试', 'cycle': 'monthly', 'amount': '1', 'operation_id': operation}))
        assert replay.replayed and replay.value == created.value
        with pytest.raises(DomainError) as reused:
            apply(ctx, CreateHolding({'name': '别的', 'cycle': 'monthly', 'operation_id': operation}))
        assert reused.value.code == 'operation_reused'
        charged = apply(ctx, RecordCharge({'charged_on': '2026-10-01', 'amount': '1', 'operation_id': uid()},
                                          target=created.value['id']))
        assert charged.status == 201 and charged.value['holding']['last_charged_on'] == '2026-10-01'
        stopped = apply(ctx, ChangeStatus({'version': charged.value['holding']['version'], 'status': 'stopped',
                                           'reason': '停用', 'operation_id': uid()}, target=created.value['id']))
        assert stopped.value['status'] == 'stopped'
        rows = app.db().execute('SELECT actor, reason FROM digital_history WHERE holding_id=? ORDER BY id',
                                (created.value['id'],)).fetchall()
        assert [tuple(row) for row in rows] == [('cli', '新建数字家当'), ('cli', '记一笔扣费'), ('cli', '停用')]


def inbox(rows, source='placeholder-mail-agent'):
    return {'format': 'digital-holdings-inbox', 'version': 1, 'source': source, 'holdings': rows}


ROWS = [
    {'source_id': 'ai-plus', 'name': '示例 AI 助手 Plus', 'kind': 'subscription', 'group': 'AI', 'amount': '20.00',
     'currency': 'USD', 'cycle': 'monthly', 'used_by': 'personal', 'paid_by': 'personal', 'channel': '卡尾号 0000',
     'evidence': [{'file': 'receipts/2026-10-01.eml', 'email_date': '2026-10-01', 'sender': 'billing@example.com'}],
     'charges': [{'charged_on': '2026-09-01', 'amount': '20.00'}, {'charged_on': '2026-10-01', 'amount': '23.40'}]},
    {'source_id': 'domain', 'name': 'example-domain.test', 'kind': '域名', 'group': '开发与云', 'amount': 150,
     'cycle': 'multi_year', 'cycle_years': 2, 'next_charge_on': '2026-10-30'},
    {'source_id': 'phone-3', 'name': '联通预付费', 'kind': 'phone', 'cycle': 'usage', 'amount': '5',
     'phone': {'number': number(3), 'carrier': '联通', 'payment': 'manual', 'last_topup_on': '2026-01-13'}},
    {'source_id': 'floating', 'name': '示例按量服务', 'cycle': 'usage', 'amount': '浮动 20–98'},
    {'name': '缺少来源编号', 'cycle': 'monthly'},
    {'source_id': 'extra', 'name': '多余字段', 'cycle': 'monthly', 'subject': '邮件标题'},
]


def write(tmp_path, document, name='inbox.json'):
    path = tmp_path / name
    path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
    return path


def run_import(capsys, path, data, *extra):
    assert manage_main(['digital-import', str(path), '--data', str(data), *extra]) == 0
    return json.loads(capsys.readouterr().out)


def holdings_count(data):
    with sqlite3.connect(data / 'inventory.sqlite3') as conn:
        return (conn.execute('SELECT COUNT(*) FROM digital_holdings').fetchone()[0],
                conn.execute('SELECT COUNT(*) FROM digital_charges').fetchone()[0])


def test_import_preview_writes_nothing_and_lists_bad_rows(tmp_path, capsys):
    data = tmp_path / 'data'
    path = write(tmp_path, inbox(ROWS))
    preview = run_import(capsys, path, data)
    assert not data.exists()  # Preview never creates or migrates storage.
    assert preview['applied'] is False and preview['migration_required'] is True
    assert preview['counts'] == {'rows': 6, 'created': 3, 'unchanged': 0, 'differs': 0, 'duplicates': 0,
                                 'errors': 3, 'charges_added': 2, 'charges_unchanged': 0}
    assert [(e['row'], e['source_id'], e['field']) for e in preview['errors']] == [
        (4, 'floating', 'amount'), (5, None, 'source_id'), (6, 'extra', 'subject')]
    assert '范围' in preview['errors'][0]['error']
    assert preview['created'][2]['number'] == '••••••••••0003'


def test_import_is_idempotent_and_reports_changes_without_overwriting(tmp_path, capsys, app):
    data = app.config['DATA_DIR']
    path = write(tmp_path, inbox(ROWS))
    preview = run_import(capsys, path, data)
    assert preview['applied'] is False and holdings_count(data) == (0, 0)
    applied = run_import(capsys, path, data, '--apply')
    assert applied['applied'] is True and applied['replayed'] is False
    assert applied['counts']['created'] == 3 and holdings_count(data) == (3, 2)
    again = run_import(capsys, path, data, '--apply')
    assert again['replayed'] is True and again['operation_id'] == applied['operation_id']
    assert holdings_count(data) == (3, 2)
    fresh = run_import(capsys, path, data, '--apply', '--operation-id', uid())
    assert fresh['replayed'] is False and fresh['counts']['created'] == 0 and fresh['counts']['unchanged'] == 3
    assert fresh['counts']['charges_unchanged'] == 2 and holdings_count(data) == (3, 2)

    changed = json.loads(json.dumps(ROWS[:3]))
    changed[0]['amount'] = '25.00'
    changed[0]['charges'].append({'charged_on': '2026-11-01', 'amount': '25.00'})
    result = run_import(capsys, write(tmp_path, inbox(changed), 'changed.json'), data, '--apply')
    assert result['counts']['differs'] == 1 and result['differs'][0]['fields'] == ['amount', 'last_charged_on']
    assert result['counts']['charges_added'] == 1 and holdings_count(data) == (3, 3)

    client = app.test_client()
    client.post('/api/login', json={'password': 'test-password'}, headers=H)
    plus = next(h for h in client.get('/api/digital/holdings').json['holdings'] if h['name'] == '示例 AI 助手 Plus')
    assert plus['amount'] == '20.00' and plus['last_charged_on'] == '2026-11-01'  # Charges added, fields kept.
    assert plus['import_source'] == {'source': 'placeholder-mail-agent', 'source_id': 'ai-plus'}
    assert plus['evidence'][0] == {'file': 'receipts/2026-10-01.eml', 'email_date': '2026-10-01',
                                   'sender': 'billing@example.com'}


def test_import_lists_suspected_duplicates_instead_of_merging(tmp_path, capsys, app, client):
    assert create(client, name='示例 AI 助手', group='ai', amount='20', currency='USD', cycle='monthly').status_code == 201
    assert create(client, name='旧联通号', kind='phone', cycle='usage',
                  phone={'number': number(3), 'payment': 'manual'}).status_code == 201
    data = app.config['DATA_DIR']
    result = run_import(capsys, write(tmp_path, inbox(ROWS[:3])), data, '--apply')
    assert result['counts']['created'] == 1 and result['counts']['duplicates'] == 2
    reasons = {row['source_id']: [m['reason'] for m in row['matches']] for row in result['duplicates']}
    assert reasons == {'ai-plus': ['名称相近'], 'phone-3': ['号码相同']}
    existing = result['duplicates'][0]['matches'][0]['id']
    confirmed = json.loads(json.dumps(ROWS[:1]))
    confirmed[0]['not_duplicate_of'] = [existing]
    second = run_import(capsys, write(tmp_path, inbox(confirmed), 'confirmed.json'), data, '--apply')
    assert second['counts']['created'] == 1 and second['counts']['duplicates'] == 0


def test_import_creates_lines_without_numbers_and_never_matches_them_by_number(tmp_path, capsys, app, client):
    assert create(client, name='示例旧线路', kind='phone', cycle='monthly').status_code == 201
    rows = [{'source_id': f'line-{index}', 'name': name, 'kind': 'phone', 'cycle': 'monthly', 'phone': {'carrier': '联通'}}
            for index, name in enumerate(('示例新线路一', '示例新线路二'))]
    result = run_import(capsys, write(tmp_path, inbox(rows)), app.config['DATA_DIR'], '--apply')
    assert result['counts']['created'] == 2 and result['counts']['duplicates'] == 0
    assert all('number' not in entry for entry in result['created'])
    risks = report(client, 'risks')
    assert risks['counts']['phone_number_missing'] == 3


def test_import_keeps_an_existing_anchor_for_off_cycle_and_late_charges(tmp_path, capsys, app, client):
    """Issue #135 over the import path: anchor 1-31, one import with an off-cycle charge, then a late one."""
    data = app.config['DATA_DIR']
    rows = [{'source_id': source_id, 'name': name, 'amount': '9.90', 'cycle': 'monthly',
             'charges': [{'charged_on': '2026-01-31', 'amount': '9.90'}]}
            for source_id, name in (('month-end', '示例月末订阅'), ('add-on', '示例月末加购'))]
    first = run_import(capsys, write(tmp_path, inbox(rows)), data, '--apply')
    ids = {entry['source_id']: entry['id'] for entry in first['created']}

    def detail(source_id, as_of):
        return client.get(f'/api/digital/holdings/{ids[source_id]}', query_string={'as_of': as_of}).json

    # The reported repro (5-03 and 9-30) and a clearly off-cycle add-on (5-15 and 9-30) both keep 1-31.
    for row, extra in zip(rows, ('2026-05-03', '2026-05-15')):
        row['charges'] += [{'charged_on': extra, 'amount': '9.90'}, {'charged_on': '2026-09-30', 'amount': '9.90'}]
    second = run_import(capsys, write(tmp_path, inbox(rows), 'second.json'), data, '--apply')
    assert second['counts']['charges_added'] == 4
    for source_id in ids:
        anchored = detail(source_id, '2026-10-01')
        assert anchored['cycle_anchor_on'] == '2026-01-31' and anchored['next_charge_inferred_on'] == '2026-10-31'
    rows[0]['charges'].append({'charged_on': '2026-11-02', 'amount': '9.90'})
    assert run_import(capsys, write(tmp_path, inbox(rows[:1]), 'third.json'), data, '--apply')['counts']['charges_added'] == 1
    month_end = detail('month-end', '2026-11-03')
    assert month_end['cycle_anchor_on'] == '2026-01-31' and month_end['next_charge_inferred_on'] == '2026-11-30'


NEW_HISTORIES = [  # (name, charges, anchor, as_of, next charge)
    ('示例周末晚扣', ['2026-01-02', '2026-01-31', '2026-02-28', '2026-03-31', '2026-08-31', '2026-09-30'],
     '2026-08-31', '2026-10-01', '2026-10-31'),
    ('示例开通日', ['2026-01-29', '2026-02-28', '2026-03-31', '2026-09-30'], '2026-03-31', '2026-10-01', '2026-10-31'),
    ('示例三月开通', ['2026-03-01', '2026-03-31', '2026-09-30'], '2026-03-31', '2026-10-01', '2026-10-31'),
    ('示例只有两笔', ['2026-05-03', '2026-09-30'], '2026-09-30', '2026-10-01', '2026-10-30'),
    ('示例夹着加购', ['2026-01-31', '2026-05-15', '2026-09-30'], '2026-01-31', '2026-10-01', '2026-10-31'),
    # PR #136 round 2: a real 28th opened in February; same-day matches break the tie, so a late month end loses.
    ('示例四月晚两天', ['2027-02-28', '2027-03-28', '2027-04-30'], '2027-03-28', '2027-06-01', '2027-06-28'),
    ('示例三月晚三天', ['2027-02-28', '2027-03-31', '2027-04-28'], '2027-04-28', '2027-06-01', '2027-06-28'),
    ('示例三月晚两天', ['2027-02-28', '2027-03-30', '2027-04-28'], '2027-04-28', '2027-06-01', '2027-06-28'),
    ('示例真实月末', ['2027-02-28', '2027-03-31', '2027-04-30'], '2027-03-31', '2027-06-01', '2027-06-30'),
]


def test_import_picks_a_new_holdings_anchor_from_its_whole_history(tmp_path, capsys, app, client):
    """PR #136 review: a first charge a few days off must not become a new holding's anchor."""
    rows = [{'source_id': f'history-{index}', 'name': name, 'amount': '9.90', 'cycle': 'monthly',
             'charges': [{'charged_on': day, 'amount': '9.90'} for day in charges]}
            for index, (name, charges, *_) in enumerate(NEW_HISTORIES)]
    result = run_import(capsys, write(tmp_path, inbox(rows)), app.config['DATA_DIR'], '--apply')
    assert result['counts']['created'] == len(rows)
    for entry, (name, _, anchor, as_of, upcoming) in zip(result['created'], NEW_HISTORIES):
        detail = client.get(f"/api/digital/holdings/{entry['id']}", query_string={'as_of': as_of}).json
        assert (name, detail['cycle_anchor_on'], detail['next_charge_inferred_on']) == (name, anchor, upcoming)


def test_import_command_creates_through_apply(app):
    with app.app_context():
        ctx = Context(app.db(), actor='cli')
        result = apply(ctx, ImportInbox({'inbox': inbox(ROWS[:2]), 'operation_id': uid()}))
        assert result.value['counts']['created'] == 2
        actors = {row[0] for row in app.db().execute('SELECT actor FROM digital_history')}
        assert actors == {'cli'}
        receipt = app.db().execute("SELECT kind FROM operations WHERE kind='digital.import'").fetchone()
        assert receipt is not None


def test_bad_inbox_envelope_is_rejected_before_storage(tmp_path, capsys):
    data = tmp_path / 'data'
    path = write(tmp_path, {'format': 'something-else', 'holdings': []})
    with pytest.raises(SystemExit):
        manage_main(['digital-import', str(path), '--data', str(data), '--apply'])
    assert 'digital-holdings-inbox' in capsys.readouterr().err
    assert not data.exists()


def test_rates_and_topup_days_come_from_config_with_data_override(app, client, seeded):
    (app.config['DATA_DIR'] / 'digital-config.json').write_text(json.dumps(
        {'rates': {'USD': '7.00'}, 'phone_topup_days': 30}), encoding='utf-8')
    summary = report(client, 'summary')
    assert summary['rates']['USD'] == '7' and summary['ai_subtotal'] == '210.00'
    risks = report(client, 'risks')
    assert risks['topup_days'] == 30 and risks['counts']['phone_topup'] == 3
    unknown = create(client, name='示例日元订阅', amount='1000', currency='XXX', cycle='monthly')
    assert unknown.status_code == 201
    unpriced = report(client, 'summary')['unpriced']
    assert [(row['name'], row['reason']) for row in unpriced] == [('示例日元订阅', '没有 XXX 的汇率')]
