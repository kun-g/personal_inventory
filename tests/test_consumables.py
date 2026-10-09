"""F6 attributes, dynamic projections and direct apply behavior on temporary data."""
from datetime import date, timedelta
import json

import pytest

from attributes import CONSUMABLE_CATEGORY, consumable_traits
from inventory.context import Context
from inventory.batches.service import merge_attribute_history
from inventory.errors import DomainError
from inventory.items.attributes import RevertAttributes, SetAttributes
from inventory.items.consumables import ConsumableAction, list_consumables
from inventory.operations import apply
from test_app import app, client, location, H, payload, uid


def make(client, location, **fields):
    body = {**payload(client, location), 'category': CONSUMABLE_CATEGORY, 'name': '焊锡',
            'quantity': 1, 'unit': '件', 'precision': 'exact', **fields}
    body['id'], body['operation_id'] = uid(), uid()
    response = client.post('/api/items', json=body, headers=H)
    assert response.status_code == 201, response.json
    return response.json


def document(**parameters):
    return {'capabilities': [], 'parameters': {
        key: {'value': str(value), 'source': 'user', 'confidence': 'confirmed', 'evidence': ''}
        for key, value in parameters.items()}}


def attrs(client, item, version=0, **parameters):
    response = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'version': version, 'operation_id': uid(), 'reason': '设置耗材', 'document': document(**parameters)})
    assert response.status_code == 200, response.json
    return response.json


def remaining(quantity=0.5, precision='estimate', unit='卷', **parameters):
    return dict(remaining_quantity=quantity, remaining_precision=precision,
                remaining_unit=unit, restock_threshold=f'少于 1 {unit}', **parameters)


def listing(client, **params):
    response = client.get('/api/consumables', query_string=params)
    assert response.status_code == 200, response.json
    return response.json


def row(client, item):
    return next(row for row in listing(client, filter='all')['items'] if row['id'] == item['id'])


def action_payload(action, version=1, **extra):
    return dict(action=action, version=version, operation_id=uid(), reason='实物核对', **extra)


def test_attributes_are_single_source_and_quantity_is_separate(client, location):
    item = make(client, location, notes='补货：少于 999 卷\n有效期：2020-01-01\n防潮')
    initial = row(client, item)
    assert initial['status'] == ['no_threshold']
    assert initial['quantity'] is None and initial['precision'] == 'unknown'
    assert not initial['damp_sensitive'] and initial['expires_on'] is None
    attrs(client, item, **remaining())
    data = row(client, item)
    assert data['status'] == ['low'] and data['needs'] == ['补货']
    assert data['reason'] == '估计余量 0.5 卷，低于阈值 1 卷'
    assert data['quantity'] == 0.5 and data['rate_source'] == 'default'
    assert data['remaining_days'] == 30 and data['version'] == 1
    current = client.get(f'/api/items/{item["id"]}').json
    assert (current['quantity'], current['unit'], current['version']) == (1, '件', 1)


def test_threshold_boundaries_unknown_and_mismatched_units(client, location):
    item = make(client, location)
    attrs(client, item, **remaining(1))
    assert row(client, item)['status'] == ['ok']
    attrs(client, item, 1, **{**remaining(1), 'restock_threshold': '不超过 1 卷'})
    assert row(client, item)['status'] == ['low']
    attrs(client, item, 2, **{**remaining(2), 'restock_threshold': '少于 200 克'})
    assert row(client, item)['status'] == ['unit_mismatch']
    attrs(client, item, 3, remaining_precision='unknown', remaining_unit='卷', restock_threshold='少于 1 卷')
    assert row(client, item)['status'] == ['unverified']
    # Partial generic attribute documents never borrow stock quantity or assume precision.
    attrs(client, item, 4, remaining_quantity='2', restock_threshold='少于 1 卷')
    assert row(client, item)['quantity'] is None


def test_dynamic_expiry_defaults_more_remaining_means_earlier_reminder(client, location):
    item = make(client, location, name='紫外树脂')
    expiry = (date.today() + timedelta(days=16)).isoformat()
    attrs(client, item, **remaining(2, unit='瓶', expires_on=expiry))
    data = row(client, item)
    assert data['remaining_days'] == 120 and data['buffer_days'] == 14
    assert data['status'] == ['expiring']
    assert data['remind_on'] == (date.today() - timedelta(days=118)).isoformat()
    assert data['runs_out_on'] == (date.today() + timedelta(days=120)).isoformat()
    attrs(client, item, 1, **remaining(3, unit='瓶', expires_on=expiry))
    assert row(client, item)['remind_on'] < data['remind_on']
    attrs(client, item, 2, **remaining(0.1, unit='瓶', expires_on=expiry))
    assert 'expiring' in row(client, item)['status']  # six days plus the 14-day buffer
    assert row(client, item)['remaining_days'] == 6


def test_fallback_window_expired_empty_and_rounding(client, location):
    item = make(client, location, name='没有默认速度的耗材')
    expiry = (date.today() + timedelta(days=30)).isoformat()
    attrs(client, item, **remaining(2, expires_on=expiry))
    assert row(client, item)['expiry_basis'] == 'window'
    assert 'expiring' in row(client, item)['status']
    assert listing(client, days=29, filter='expiry')['items'] == []
    attrs(client, item, 1, **remaining(0, expires_on=(date.today() - timedelta(days=1)).isoformat()))
    assert 'expired' in row(client, item)['status']
    solder = make(client, location)
    attrs(client, solder, **remaining(0.025, expires_on=date.today().isoformat()))
    assert row(client, solder)['remaining_days'] == 2  # .5 rounds up
    assert 'expiring' in row(client, solder)['status']
    attrs(client, solder, 1, **remaining(0, expires_on=date.today().isoformat()))
    assert row(client, solder)['remaining_days'] == 0
    assert 'expiring' in row(client, solder)['status']


def test_desiccant_thirty_days_and_filters(client, location):
    item = make(client, location, name='PLA 打印耗材')
    attrs(client, item, **remaining(5, moisture_proof='是'))
    data = row(client, item)
    assert data['desiccant_due'] and data['damp_hint'] == '打印前先烘干'
    for version, days, due in ((1, 29, False), (2, 30, True), (3, 31, True)):
        attrs(client, item, version, **remaining(5, moisture_proof='是',
              desiccant_replaced_on=(date.today() - timedelta(days=days)).isoformat()))
        assert row(client, item)['desiccant_due'] is due
        assert len(listing(client, filter='moisture')['items']) == int(due)
    assert listing(client, filter='restock')['items'] == []
    assert listing(client, filter='expiry')['items'] == []
    assert client.get('/api/consumables', query_string={'category': '耗材'}).status_code == 400


def test_only_present_consumable_category_is_tracked(client, location):
    live = make(client, location)
    make(client, location, condition='disposed')
    make(client, location, condition='incoming')
    make(client, location, category='电子工具与耗材/线材与电源')
    make(client, location, category='书籍与资料/书籍', notes='防潮')
    assert [r['id'] for r in listing(client, filter='all')['items']] == [live['id']]


@pytest.mark.parametrize('params', [{'days': 0}, {'days': 366}, {'days': 'x'}, {'filter': 'nope'}])
def test_invalid_query(client, params):
    assert client.get('/api/consumables', query_string=params).status_code == 400


@pytest.mark.parametrize('parameter,value', [('remaining_quantity', '-1'), ('remaining_quantity', 'nan'),
    ('remaining_quantity', '1e100'), ('remaining_precision', 'maybe'), ('remaining_unit', 'x'*21),
    ('expires_on', '2026-02-30'), ('desiccant_replaced_on', 'yesterday'), ('restock_threshold', '少于 '+ '9'*110+' 卷')])
def test_invalid_attributes(client, location, parameter, value):
    item = make(client, location)
    response = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'version': 0, 'operation_id': uid(), 'reason': '设置耗材', 'document': document(**{parameter: value})})
    assert response.status_code == 400


def test_direct_apply_all_actions_receipts_versions_audit_and_revert(app, client, location):
    item = make(client, location)
    attrs(client, item, **remaining(moisture_proof='是', expires_on='2027-01-31'))
    with app.app_context():
        conn = app.db()
        ctx = Context(conn, actor='mcp', merge_attribute_history=merge_attribute_history)
        version = 1
        for action, extra in [('record_remaining', dict(quantity=0.2, precision='estimate', unit='卷')),
                              ('restock', dict(quantity=2, precision='estimate', unit='卷')),
                              ('replace_desiccant', {})]:
            data = action_payload(action, version, **extra)
            command = ConsumableAction(data, target=item['id'])
            result = apply(ctx, command)
            version += 1
            assert result.value['version'] == version and not result.replayed
            assert apply(ctx, command).replayed
            history = conn.execute('SELECT * FROM attribute_history WHERE id=?', (result['history_id'],)).fetchone()
            assert history['reason'].startswith('[agent] ')
            receipt = conn.execute('SELECT * FROM operations WHERE id=?', (data['operation_id'],)).fetchone()
            assert receipt['actor'] == 'mcp' and receipt['reason'].startswith('[agent] ')
            assert result['document']['parameters']['expires_on']['value'] == '2027-01-31'
            with pytest.raises(DomainError) as conflict:
                apply(ctx, ConsumableAction({**data, 'operation_id': uid()}, target=item['id']))
            assert conflict.value.code == 'version_conflict'
            with pytest.raises(DomainError) as reused:
                apply(ctx, ConsumableAction({**data, 'reason': 'different'}, target=item['id']))
            assert reused.value.code == 'operation_reused'
        assert conn.execute('SELECT count(*) FROM attribute_history').fetchone()[0] == 4
        assert conn.execute('SELECT quantity FROM items WHERE id=?', (item['id'],)).fetchone()[0] == 1
        traits = consumable_traits(result['document'])
        assert traits['quantity'] == 2 and traits['desiccant_replaced_on'] == date.today().isoformat()
        restored = apply(ctx, RevertAttributes(dict(operation_id=uid(), version=4,
                         history_id=result['history_id'], reason='撤销误记'), target=item['id']))
        assert consumable_traits(restored['document'])['desiccant_replaced_on'] is None
        assert apply(ctx, command).value == result.value  # replay stays historical after undo


def test_http_actions_and_unknown(app, client, location):
    item = make(client, location)
    attrs(client, item, **remaining(moisture_proof='是'))
    path = f'/api/consumables/{item["id"]}/actions'
    body = action_payload('replace_desiccant')
    response = client.post(path, headers=H, json=body)
    assert response.status_code == 200 and response.json['version'] == 2
    assert client.post(path, headers=H, json=body).headers['X-Inventory-Replayed'] == 'true'
    assert not row(client, item)['desiccant_due']
    assert row(client, item)['desiccant_due_on'] == (date.today()+timedelta(days=30)).isoformat()
    assert row(client, item)['damp_hint'] == '打印前先烘干'
    unknown = client.post(path, headers=H, json=action_payload('record_remaining', 2, quantity=None, precision='unknown', unit='卷'))
    assert unknown.status_code == 200
    assert row(client, item)['quantity'] is None
    assert 'remaining_quantity' not in unknown.json['document']['parameters']


@pytest.mark.parametrize('action,extra', [('restock', dict(quantity=0.5, precision='exact', unit='卷')),
    ('restock', dict(quantity=2, precision='exact', unit='克')), ('restock', dict(precision='unknown', unit='卷')),
    ('record_remaining', dict(quantity=True, precision='exact', unit='卷')),
    ('record_remaining', dict(quantity=-1, precision='exact', unit='卷')),
    ('record_remaining', dict(quantity=1, precision='unknown', unit='卷')),
    ('record_remaining', dict(quantity=1, precision='exact', unit='')), ('bad', {})])
def test_rejected_actions_leave_no_history_or_receipt(app, client, location, action, extra):
    item = make(client, location)
    attrs(client, item, **remaining())
    with app.app_context():
        conn = app.db()
        data = action_payload(action, **extra)
        with pytest.raises(DomainError):
            apply(Context(conn), ConsumableAction(data, target=item['id']))
        assert conn.execute('SELECT count(*) FROM attribute_history').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM operations WHERE id=?', (data['operation_id'],)).fetchone()[0] == 0


def test_action_rollback_if_receipt_fails(app, client, location):
    item = make(client, location)
    attrs(client, item, **remaining())
    with app.app_context():
        conn = app.db()
        conn.execute("CREATE TEMP TRIGGER fail_receipt BEFORE INSERT ON operations BEGIN SELECT RAISE(ABORT,'receipt failure'); END")
        import sqlite3
        with pytest.raises(sqlite3.IntegrityError, match='receipt failure'):
            apply(Context(conn), ConsumableAction(action_payload('restock', quantity=2, precision='exact', unit='卷'), target=item['id']))
        assert conn.execute('SELECT version FROM item_attributes').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM attribute_history').fetchone()[0] == 1


def test_rate_uses_attribute_observations_ignoring_metadata_and_restock(app, client, location, monkeypatch):
    item = make(client, location, name='紫外树脂')
    dates = [('2026-09-01', 5), ('2026-09-11', 3), ('2026-09-21', 7), ('2026-10-01', 5)]
    with app.app_context():
        conn = app.db()
        version = 0
        for stamp, amount in dates:
            monkeypatch.setattr('inventory.items.attributes.now', lambda stamp=stamp: stamp+'T12:00:00Z')
            doc = document(**remaining(amount, unit='瓶', expires_on='2026-10-25'))
            apply(Context(conn), SetAttributes(dict(operation_id=uid(), version=version, reason='余量观察', document=doc), target=item['id']))
            version += 1
            if version == 1:
                # An expiry-only edit must not shorten the first ten-day interval.
                monkeypatch.setattr('inventory.items.attributes.now', lambda: '2026-09-09T12:00:00Z')
                doc['parameters']['expires_on']['value'] = '2026-11-01'
                apply(Context(conn), SetAttributes(dict(operation_id=uid(), version=version, reason='更正有效期', document=doc), target=item['id']))
                version += 1
        result = list_consumables(conn, mode='all', today=date(2026, 10, 9))['items'][0]
        assert result['consumption_rate'] == pytest.approx(0.2)
        assert result['rate_source'] == 'history' and result['rate_sample_days'] == 20
        assert result['remaining_days'] == 17 and 'expiring' in result['status']
        assert result['quantity'] == pytest.approx(3.4) and result['observed_quantity'] == 5
        # A same-day correction replaces the old endpoint instead of retaining its rate.
        monkeypatch.setattr('inventory.items.attributes.now', lambda: '2026-10-01T13:00:00Z')
        apply(Context(conn), ConsumableAction(action_payload('record_remaining', version, quantity=0.2, precision='estimate', unit='瓶'), target=item['id']))
        result = list_consumables(conn, mode='all', today=date(2026, 10, 9))['items'][0]
        assert result['consumption_rate'] == pytest.approx(0.44)
        assert result['remaining_days'] == 0 and 'expiring' not in result['status']


@pytest.mark.parametrize('first,second,days', [(remaining(5), remaining(3), 6),
    (remaining(5), remaining(3, unit='克'), 10),
    (remaining(5, precision='unknown'), remaining(3), 10)])
def test_unusable_rate_segments_fall_back(app, client, location, monkeypatch, first, second, days):
    item = make(client, location)
    attrs(client, item, **first)
    with app.app_context():
        conn = app.db()
        conn.execute('UPDATE attribute_history SET created_at=?', ('2026-09-01T12:00:00Z',))
        conn.commit()
    stamp = (date(2026, 9, 1) + timedelta(days=days)).isoformat()
    monkeypatch.setattr('inventory.items.attributes.now', lambda: stamp+'T12:00:00Z')
    attrs(client, item, 1, **second)
    assert row(client, item)['rate_source'] != 'history'


def test_huge_estimate_does_not_overflow_dates(client, location):
    item = make(client, location, name='胶水')
    attrs(client, item, **remaining(1e9, unit='支', expires_on='9999-12-31'))
    data = row(client, item)
    assert data['runs_out_on'] is None and data['remind_on'] is None
    assert 'expiring' in data['status']


def test_mcp_actions_lost_response_and_new_key(app, client, location):
    import anyio
    import httpx
    from inventory_mcp import InventoryClient, create_server

    item = make(client, location)
    attrs(client, item, **remaining(moisture_proof='是'))
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    backend = httpx.WSGITransport(app)
    lost = False

    def handler(request):
        nonlocal lost
        response = backend.handle_request(request)
        if request.method == 'POST' and request.url.path.endswith('/actions') and not lost:
            assert '/api/agent/consumables/' in request.url.path
            assert response.status_code == 200
            lost = True
            response.read()
            raise httpx.ReadTimeout('lost response', request=request)
        return response

    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.MockTransport(handler))

    async def workflow():
        server = create_server(inventory)

        async def invoke(name, **arguments):
            result = await server.call_tool(name, arguments)
            return json.loads(result[0].text)

        fields = dict(item_id=item['id'], action='record_remaining', quantity=0.2,
                      precision='estimate', unit='卷', reason='用户口述余量')
        with pytest.raises(Exception, match='request_key'):
            await invoke('update_consumable', **fields, request_key='')
        with pytest.raises(Exception, match='库存 HTTP 请求失败'):
            await invoke('update_consumable', **fields, request_key='count-1')
        retry = await invoke('update_consumable', **fields, request_key='count-1')
        assert retry['replayed'] and retry['result']['version'] == 2
        assert retry['result']['document']['parameters']['remaining_quantity']['source'] == 'record'
        assert retry['result']['document']['parameters']['remaining_unit']['source'] == 'record'
        assert retry['result']['document']['parameters']['remaining_unit']['confidence'] == 'inferred'
        another = await invoke('update_consumable', **fields, request_key='count-2')
        assert not another['replayed'] and another['result']['version'] == 3
        restock = await invoke('update_consumable', **{**fields, 'action': 'restock', 'quantity': 2}, request_key='restock-1')
        assert restock['result']['version'] == 4
        replaced = await invoke('update_consumable', item_id=item['id'], action='replace_desiccant',
                                reason='更换干燥剂', request_key='desiccant-1')
        assert replaced['result']['version'] == 5
        assert (await invoke('list_consumables', filter='moisture'))['items'] == []
        assert (await invoke('list_consumables', filter='restock'))['items'] == []
        seen = (await invoke('list_consumables', filter='all'))['items'][0]
        assert seen['quantity'] == 2 and seen['desiccant_replaced_on'] == date.today().isoformat()
        undone = await invoke('revert_change', item_id=item['id'], entity='attributes',
                              history_id=replaced['result']['history_id'], reason='撤销误记', request_key='undo-1')
        assert undone['result']['version'] == 6
        assert len((await invoke('list_consumables', filter='moisture'))['items']) == 1
    try:
        anyio.run(workflow)
    finally:
        inventory.close()


@pytest.mark.parametrize('fields', [{'category': '书籍与资料/书籍'}, {'condition': 'disposed'}, {'condition': 'incoming'}])
def test_actions_reject_out_of_scope_items(app, client, location, fields):
    item = make(client, location, **fields)
    with app.app_context():
        with pytest.raises(DomainError):
            apply(Context(app.db()), ConsumableAction(action_payload('record_remaining', 0,
                  quantity=1, precision='estimate', unit='卷'), target=item['id']))
        assert app.db().execute('SELECT count(*) FROM attribute_history').fetchone()[0] == 0


def test_desiccant_requires_marker_and_actions_require_operation_reason_version(app, client, location):
    item = make(client, location)
    attrs(client, item, **remaining())
    with app.app_context():
        ctx = Context(app.db())
        with pytest.raises(DomainError, match='防潮'):
            apply(ctx, ConsumableAction(action_payload('replace_desiccant'), target=item['id']))
        valid = action_payload('record_remaining', quantity=1, precision='estimate', unit='卷')
        for overrides in ({'reason': ''}, {'operation_id': None}, {'version': True}, {'version': None}):
            with pytest.raises(DomainError):
                apply(ctx, ConsumableAction({**valid, **overrides}, target=item['id']))


def test_rate_calendar_days_match_local_reminder_calendar(app, client, location, monkeypatch):
    import os
    import time
    if not hasattr(time, 'tzset'):
        pytest.skip('tzset unavailable')
    old_timezone = os.environ.get('TZ')
    monkeypatch.setenv('TZ', 'Asia/Singapore')
    time.tzset()
    try:
        item = make(client, location)
        monkeypatch.setattr('inventory.items.attributes.now', lambda: '2026-09-01T23:00:00Z')
        attrs(client, item, **remaining(5))  # local September 2
        monkeypatch.setattr('inventory.items.attributes.now', lambda: '2026-09-08T00:00:00Z')
        attrs(client, item, 1, **remaining(3))  # only six local calendar days later
        assert row(client, item)['rate_source'] == 'default'
    finally:
        if old_timezone is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = old_timezone
        time.tzset()


def set_clock(monkeypatch, day):
    monkeypatch.setattr('inventory.items.attributes.now', lambda: day + 'T12:00:00Z')


def dated_action(app, item, monkeypatch, day, action='record_remaining', version=1, **fields):
    set_clock(monkeypatch, day)
    with app.app_context():
        return apply(Context(app.db()), ConsumableAction(action_payload(action, version, **fields), target=item['id']))


def on_date(app, day):
    with app.app_context():
        return list_consumables(app.db(), mode='all', today=date.fromisoformat(day))['items'][0]


@pytest.mark.parametrize('name,unit,quantity,buffer', [('焊锡', '卷', 0.5, 7), ('树脂', '瓶', 0.5, 14)])
def test_expiry_buffer_triggers_on_reminder_day(app, client, location, monkeypatch, name, unit, quantity, buffer):
    set_clock(monkeypatch, '2026-10-01')
    item = make(client, location, name=name)
    expiry = date(2026, 10, 1) + timedelta(days=30 + buffer)
    attrs(client, item, **remaining(quantity, unit=unit, expires_on=expiry.isoformat()))
    result = on_date(app, '2026-10-01')
    assert result['remaining_days'] == 30
    assert result['runs_out_on'] < result['expires_on']  # buffer still matters before expected expiry
    assert result['remind_on'] == '2026-10-01'
    assert 'expiring' in result['status']
    attrs(client, item, 1, **remaining(quantity, unit=unit, expires_on=(expiry + timedelta(days=1)).isoformat()))
    assert 'expiring' not in on_date(app, '2026-10-01')['status']


def test_projected_remaining_ages_without_writes_or_moving_deadline(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-10-01')
    item = make(client, location)
    attrs(client, item, **{**remaining(0.5, precision='exact'), 'restock_threshold': '少于 0.4 卷'})
    first = on_date(app, '2026-10-01')
    later = on_date(app, '2026-10-11')
    depleted = on_date(app, '2026-11-10')
    assert first['quantity'] == 0.5 and first['precision'] == 'exact' and not first['projected']
    assert 'low' not in first['status']
    assert later['quantity'] == pytest.approx(1/3) and later['precision'] == 'estimate' and later['projected']
    assert later['remaining_days'] == 20 and 'low' in later['status']
    assert first['runs_out_on'] == later['runs_out_on'] == depleted['runs_out_on'] == '2026-10-31'
    assert depleted['quantity'] == 0 and depleted['remaining_days'] == 0
    assert later['observed_quantity'] == 0.5 and later['observed_on'] == '2026-10-01'
    assert later['observed_precision'] == 'exact'
    saved = client.get(f'/api/items/{item["id"]}/attributes').json
    assert saved['version'] == 1 and len(saved['history']) == 1
    assert saved['document']['parameters']['remaining_quantity']['value'] == '0.5'
    assert client.get(f'/api/items/{item["id"]}').json['quantity'] == 1


def test_no_speed_does_not_invent_daily_usage(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-10-01')
    item = make(client, location, name='无默认速度耗材')
    attrs(client, item, **remaining(2))
    result = on_date(app, '2026-10-20')
    assert result['quantity'] == 2 and not result['projected']
    assert result['runs_out_on'] is None and result['rate_source'] == 'unavailable'


@pytest.mark.parametrize('name,unit,amount,total_days,buffer', [
    ('焊锡', '卷', 0.025, 2, 7),
    ('焊锡', '卷', 0.024999999999, 1, 7),
    ('焊锡', '卷', 0.025000000001, 2, 7),
    ('PLA', '卷', 0.01, 1, 7),
    ('树脂', '瓶', 0.075, 5, 14),
    ('胶', '支', 0.0125, 2, 14),
    ('热缩', '卷', 0.025, 5, 7),
    ('电池', '节', 0.05, 5, 14),
])
def test_half_day_decay_keeps_deadline_and_expiry(app, client, location, monkeypatch,
                                                name, unit, amount, total_days, buffer):
    observed = date(2026, 10, 1)
    set_clock(monkeypatch, observed.isoformat())
    item = make(client, location, name=name)
    expiry = observed + timedelta(days=total_days + buffer)
    attrs(client, item, **remaining(amount, unit=unit, expires_on=expiry.isoformat()))
    for age in range(total_days + 2):
        today = observed + timedelta(days=age)
        result = on_date(app, today.isoformat())
        expected = max(0, total_days - age)
        assert result['remaining_days'] == expected
        assert result['runs_out_on'] == (observed + timedelta(days=total_days)).isoformat()
        assert result['remind_on'] == (expiry - timedelta(days=expected + buffer)).isoformat()
        assert 'expiring' in result['status']


@pytest.mark.parametrize('start,amount', [(0.15, 0.05), (0.45, 0.15)])
def test_history_rate_half_day_uses_exact_ratio(app, client, location, monkeypatch, start, amount):
    set_clock(monkeypatch, '2026-09-24')
    item = make(client, location, name='树脂')
    attrs(client, item, **remaining(start, unit='瓶', expires_on='2026-10-19'))
    dated_action(app, item, monkeypatch, '2026-10-01', quantity=amount, precision='estimate', unit='瓶')
    for age in range(6):
        today = date(2026, 10, 1) + timedelta(days=age)
        result = on_date(app, today.isoformat())
        assert result['rate_source'] == 'history' and result['rate_sample_days'] == 7
        assert result['remaining_days'] == max(0, 4 - age)  # 3.5 days, then 2.5, 1.5, 0.5
        assert result['runs_out_on'] == '2026-10-05'
        assert 'expiring' in result['status']


def test_revert_removes_bad_observation_and_can_redo_branch(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-10-01')
    item = make(client, location, name='树脂')
    attrs(client, item, **remaining(2, unit='瓶', expires_on='2026-10-25'))
    original = on_date(app, '2026-10-09')
    mistaken = dated_action(app, item, monkeypatch, '2026-10-08', quantity=0.1, precision='estimate', unit='瓶')
    bad = on_date(app, '2026-10-09')
    assert bad['rate_source'] == 'history' and 'expiring' not in bad['status']
    with app.app_context():
        reverted = apply(Context(app.db(), merge_attribute_history=merge_attribute_history), RevertAttributes(dict(operation_id=uid(), version=2,
                         history_id=mistaken['history_id'], reason='撤销误记'), target=item['id']))
    restored = on_date(app, '2026-10-09')
    assert restored['rate_source'] == 'default' and restored['remaining_days'] == 112
    assert restored['observed_on'] == '2026-10-01'
    for key in ('quantity', 'consumption_rate', 'runs_out_on', 'status'):
        assert restored[key] == original[key]
    with app.app_context():
        apply(Context(app.db(), merge_attribute_history=merge_attribute_history), RevertAttributes(dict(operation_id=uid(), version=3,
              history_id=reverted['history_id'], reason='恢复先前记录'), target=item['id']))
    redone = on_date(app, '2026-10-09')
    assert redone['rate_source'] == 'history' and redone['quantity'] == bad['quantity']


def test_revert_older_edit_removes_later_overwritten_observations(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-09-01')
    item = make(client, location, name='树脂')
    attrs(client, item, **remaining(5, unit='瓶'))
    first = dated_action(app, item, monkeypatch, '2026-09-11', quantity=4, precision='estimate', unit='瓶')
    dated_action(app, item, monkeypatch, '2026-09-21', version=2, quantity=2, precision='estimate', unit='瓶')
    set_clock(monkeypatch, '2026-10-01')
    with app.app_context():
        apply(Context(app.db(), merge_attribute_history=merge_attribute_history), RevertAttributes(dict(operation_id=uid(), version=3,
              history_id=first['history_id'], reason='撤销错误分支'), target=item['id']))
    result = on_date(app, '2026-10-01')
    assert result['rate_source'] == 'default' and result['observed_on'] == '2026-09-01'
    assert result['observed_quantity'] == 5 and result['quantity'] == pytest.approx(4.5)


def test_same_day_correction_replaces_bad_endpoint(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-10-01')
    item = make(client, location, name='树脂')
    attrs(client, item, **remaining(2, unit='瓶', expires_on='2026-10-25'))
    dated_action(app, item, monkeypatch, '2026-10-08', quantity=0.1, precision='estimate', unit='瓶')
    assert on_date(app, '2026-10-09')['rate_source'] == 'history'
    corrected = dated_action(app, item, monkeypatch, '2026-10-08', version=2,
                             quantity=2, precision='estimate', unit='瓶')
    result = on_date(app, '2026-10-09')
    assert result['rate_source'] == 'default' and result['observed_on'] == '2026-10-08'
    assert result['remaining_days'] == 119 and 'expiring' in result['status']
    with app.app_context():
        apply(Context(app.db(), merge_attribute_history=merge_attribute_history), RevertAttributes(dict(operation_id=uid(), version=3,
              history_id=corrected['history_id'], reason='撤销更正'), target=item['id']))
    assert on_date(app, '2026-10-09')['rate_source'] == 'history'


@pytest.mark.parametrize('explicit,expected_days,expected_rate', [(True, 10, 0.2), (False, 40, 0.05)])
def test_same_quantity_observation_differs_from_metadata_edit(app, client, location, monkeypatch, explicit, expected_days, expected_rate):
    set_clock(monkeypatch, '2026-09-01')
    item = make(client, location, name='树脂')
    fields = remaining(5, unit='瓶', expires_on='2026-11-30')
    attrs(client, item, **fields)
    if explicit:
        dated_action(app, item, monkeypatch, '2026-10-01', quantity=5, precision='estimate', unit='瓶')
    else:
        set_clock(monkeypatch, '2026-10-01')
        attrs(client, item, 1, **{**fields, 'moisture_proof': '是'})
    dated_action(app, item, monkeypatch, '2026-10-11', version=2, quantity=3, precision='estimate', unit='瓶')
    result = on_date(app, '2026-10-11')
    assert result['rate_sample_days'] == expected_days
    assert result['consumption_rate'] == pytest.approx(expected_rate)
    assert ('expiring' in result['status']) is not explicit


def test_repeated_identical_action_with_new_key_refreshes_observation_date(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-09-01')
    item = make(client, location, name='树脂')
    attrs(client, item, **remaining(5, unit='瓶'))
    first = dated_action(app, item, monkeypatch, '2026-09-10', quantity=5, precision='estimate', unit='瓶')
    second = dated_action(app, item, monkeypatch, '2026-10-01', version=2,
                          quantity=5, precision='estimate', unit='瓶')
    assert first['document'] == second['document']  # cannot infer intention from document differences
    assert on_date(app, '2026-10-01')['observed_on'] == '2026-10-01'
    dated_action(app, item, monkeypatch, '2026-10-11', version=3, quantity=3, precision='estimate', unit='瓶')
    assert on_date(app, '2026-10-11')['consumption_rate'] == pytest.approx(0.2)


def test_frequent_observations_accumulate_to_seven_days(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-10-01')
    item = make(client, location, name='树脂')
    attrs(client, item, **remaining(10, unit='瓶'))
    for offset in range(1, 15):
        day = (date(2026, 10, 1) + timedelta(days=offset)).isoformat()
        dated_action(app, item, monkeypatch, day, version=offset,
                     quantity=10-offset*0.2, precision='estimate', unit='瓶')
        result = on_date(app, day)
        assert result['rate_source'] == ('default' if offset < 7 else 'history')
        if offset >= 7:
            assert result['consumption_rate'] == pytest.approx(0.2)
            assert result['rate_sample_days'] == (7 if offset < 14 else 14)


@pytest.mark.parametrize('baseline', [None, 0])
def test_restock_positive_total_even_when_previous_amount_unknown(app, client, location, baseline):
    item = make(client, location)
    if baseline is None:
        attrs(client, item, remaining_precision='unknown', remaining_unit='卷')
    else:
        attrs(client, item, **remaining(baseline))
    with app.app_context():
        with pytest.raises(DomainError, match='大于 0'):
            apply(Context(app.db()), ConsumableAction(action_payload('restock', quantity=0,
                  precision='estimate', unit='卷'), target=item['id']))
        assert app.db().execute('SELECT version FROM item_attributes').fetchone()[0] == 1


@pytest.mark.parametrize('prefix', ['/api', '/api/agent'])
@pytest.mark.parametrize('operation', ['missing', None, 'bad'])
def test_http_actions_require_explicit_uuid_operation_id(client, location, prefix, operation):
    item = make(client, location)
    attrs(client, item, **remaining(moisture_proof='是'))
    body = action_payload('replace_desiccant')
    if operation == 'missing':
        del body['operation_id']
    else:
        body['operation_id'] = operation
    response = client.post(f'{prefix}/consumables/{item["id"]}/actions', headers=H, json=body)
    assert response.status_code == 400 and response.json['code'] == 'invalid'
    assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 1


def test_actions_preserve_item_and_project_with_both_reserved_and_held(app, client, location):
    from test_reservations import create_project, move, current_item
    item = make(client, location, quantity=10, condition='usable')
    attrs(client, item, **remaining(moisture_proof='是'))
    project = create_project(client)
    held = move(client, project, 'checkout', item, 2, disposition='hold')
    assert held.status_code == 200
    reserved = move(client, held.json['project'], 'reserve', current_item(client, item), 2)
    assert reserved.status_code == 200
    item_before = client.get(f'/api/items/{item["id"]}').json
    history_before = client.get(f'/api/items/{item["id"]}/history').json
    project_before = client.get(f'/api/projects/{project["id"]}').json
    assert item_before['availability']['held'] == item_before['availability']['reserved'] == 2
    for version, action, fields in [(1, 'record_remaining', dict(quantity=0.2, precision='estimate', unit='卷')),
                                    (2, 'restock', dict(quantity=2, precision='estimate', unit='卷')),
                                    (3, 'replace_desiccant', {})]:
        with app.app_context():
            apply(Context(app.db()), ConsumableAction(action_payload(action, version, **fields), target=item['id']))
        assert client.get(f'/api/items/{item["id"]}').json == item_before
        assert client.get(f'/api/items/{item["id"]}/history').json == history_before
        assert client.get(f'/api/projects/{project["id"]}').json == project_before


def test_restock_compares_to_aged_amount_not_old_observation(app, client, location, monkeypatch):
    observed = (date.today() - timedelta(days=30)).isoformat()
    set_clock(monkeypatch, observed)
    item = make(client, location)
    attrs(client, item, **remaining(1))  # 0.5 remains today at the default rate
    set_clock(monkeypatch, date.today().isoformat())
    with app.app_context():
        saved = apply(Context(app.db()), ConsumableAction(action_payload('restock', quantity=0.75,
                      precision='estimate', unit='卷'), target=item['id']))
    assert saved['document']['parameters']['remaining_quantity']['value'] == '0.75'
    assert row(client, item)['quantity'] == 0.75
    assert row(client, item)['rate_source'] == 'default'  # restock isn't a usage segment


def test_legacy_revert_receipt_uses_unique_before_snapshot(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-10-01')
    item = make(client, location, name='树脂')
    attrs(client, item, **remaining(2, unit='瓶', expires_on='2026-10-25'))
    mistaken = dated_action(app, item, monkeypatch, '2026-10-08', quantity=0.1, precision='estimate', unit='瓶')
    with app.app_context():
        conn = app.db()
        op = uid()
        apply(Context(conn, merge_attribute_history=merge_attribute_history), RevertAttributes(dict(operation_id=op, version=2,
              history_id=mistaken['history_id'], reason='撤销误记'), target=item['id']))
        conn.execute("UPDATE operations SET result=json_remove(result,'$.reverted_history_id') WHERE id=?", (op,))
        conn.commit()
    result = on_date(app, '2026-10-09')
    assert result['rate_source'] == 'default' and result['observed_on'] == '2026-10-01'
    assert 'expiring' in result['status']


def test_mcp_restock_replaces_unit_provenance_but_keeps_other_facts(app, client, location):
    item = make(client, location)
    attrs(client, item, **remaining())
    with app.app_context():
        result = apply(Context(app.db(), actor='mcp'), ConsumableAction(action_payload('restock',
                       quantity=2, precision='estimate', unit='卷'), target=item['id']))
    facts = result['document']['parameters']
    assert facts['remaining_unit']['value'] == '卷'
    assert (facts['remaining_unit']['source'], facts['remaining_unit']['confidence']) == ('record', 'inferred')
    assert (facts['restock_threshold']['source'], facts['restock_threshold']['confidence']) == ('user', 'confirmed')


def test_ambiguous_legacy_revert_does_not_invent_observation_date(app, client, location, monkeypatch):
    set_clock(monkeypatch, '2026-10-01')
    item = make(client, location, name='树脂')
    attrs(client, item, **remaining(2, unit='瓶'))
    attrs(client, item, 1, **remaining(2, unit='瓶'))
    mistaken = dated_action(app, item, monkeypatch, '2026-10-08', version=2,
                            quantity=0.1, precision='estimate', unit='瓶')
    with app.app_context():
        conn = app.db()
        op = uid()
        apply(Context(conn, merge_attribute_history=merge_attribute_history), RevertAttributes(dict(operation_id=op, version=3,
              history_id=mistaken['history_id'], reason='撤销误记'), target=item['id']))
        conn.execute("UPDATE operations SET result=json_remove(result,'$.reverted_history_id') WHERE id=?", (op,))
        conn.commit()
    for day in ('2026-10-09', '2026-10-19'):
        result = on_date(app, day)
        assert result['observed_on'] is None and result['runs_out_on'] is None
        assert result['rate_source'] == 'default' and result['quantity'] == 2
        assert not result['projected']
