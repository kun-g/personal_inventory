"""Consumable restock/expiry endpoint tests use only temporary SQLite and synthetic photos."""
from datetime import date, timedelta

from test_app import app, client, H, payload, uid


def box(client, name='耗材盒', code=None):
    loc = dict(id=uid(), code=code or ('CONS' + uid()[:4].upper()), name=name)
    assert client.post('/api/locations', json=loc, headers=H).status_code == 201
    return loc['id']


def make(client, location, **fields):
    body = {**payload(client, location), 'category': '电子工具与耗材/耗材', **fields}
    body['id'] = fields.get('id', uid())
    body['operation_id'] = uid()
    response = client.post('/api/items', json=body, headers=H)
    assert response.status_code == 201, response.json
    return response.json


def listing(client, **params):
    response = client.get('/api/consumables', query_string=params)
    assert response.status_code == 200, response.json
    return response.json


def find(data, item_id):
    return next(row for row in data['items'] if row['id'] == item_id)


def test_low_threshold_and_reason(client):
    location = box(client)
    low = make(client, location, name='焊锡丝', quantity=0.5, precision='estimate', unit='卷',
               notes='补货：少于 1 卷')
    ok = make(client, location, name='热缩管', quantity=3, precision='exact', unit='卷',
              notes='补货：少于 1 卷')
    data = listing(client)
    assert set(find(data, low['id'])['status']) == {'low'}
    assert find(data, low['id'])['reason'] == '估计余量 0.5 卷，低于阈值 1 卷'
    assert find(data, low['id'])['needs'] == ['补货']
    assert all(row['id'] != ok['id'] for row in data['items'])
    assert data['summary']['low'] == 1


def test_unknown_precision_needs_estimate(client):
    location = box(client)
    item = make(client, location, name='胶水', quantity=None, precision='unknown', unit='支',
                notes='补货：少于 2 支')
    row = find(listing(client), item['id'])
    assert set(row['status']) == {'unverified'}
    assert row['needs'] == ['确认余量']


def test_unit_mismatch_is_not_low(client):
    location = box(client)
    item = make(client, location, name='焊锡', quantity=2, precision='exact', unit='卷',
                notes='补货：少于 200 克')
    row = find(listing(client), item['id'])
    assert 'unit_mismatch' in row['status'] and 'low' not in row['status']
    assert row['needs'] == ['核对单位']


def test_expiry_window_and_expired(client):
    location = box(client)
    soon = make(client, location, name='树脂', quantity=1, precision='exact', unit='瓶',
                notes=f'有效期：{date.today() + timedelta(days=10):%Y-%m-%d}')
    past = make(client, location, name='旧胶水', quantity=1, precision='exact', unit='支',
                notes=f'有效期：{date.today() - timedelta(days=1):%Y-%m-%d}')
    data = listing(client)
    assert 'expiring' in find(data, soon['id'])['status']
    assert find(data, soon['id'])['days_left'] == 10
    assert 'expired' in find(data, past['id'])['status']
    assert find(data, past['id'])['days_left'] == -1
    assert data['summary']['expiring'] == 1 and data['summary']['expired'] == 1


def test_days_boundary(client):
    location = box(client)
    edge = make(client, location, name='电池', quantity=1, precision='exact', unit='节',
                notes=f'有效期：{date.today() + timedelta(days=30):%Y-%m-%d}')
    assert 'expiring' in find(listing(client), edge['id'])['status']
    assert all(row['id'] != edge['id'] for row in listing(client, days=29)['items'])
    assert 'expiring' in find(listing(client, days=365), edge['id'])['status']


def test_damp_flag_and_attention_filter(client):
    location = box(client)
    damp = make(client, location, name='PLA 耗材', quantity=5, precision='estimate', unit='卷',
                notes='防潮\n补货：少于 1 卷')
    row = find(listing(client), damp['id'])
    assert row['damp_sensitive'] is True
    assert '防潮检查' in row['needs']
    assert row['attention'] is True
    # A well-stocked damp item is still surfaced by the attention filter.
    assert [r['id'] for r in listing(client)['items']] == [damp['id']]


def test_category_only_consumable_reports_no_threshold(client):
    location = box(client)
    plain = make(client, location, name='强力胶', category='电子工具与耗材/耗材')
    row = find(listing(client), plain['id'])
    assert set(row['status']) == {'no_threshold'}
    assert row['needs'] == ['设置阈值']


def test_non_consumables_excluded_and_all_filter(client):
    location = box(client)
    tracked = make(client, location, name='焊锡', quantity=1, precision='exact', unit='卷',
                   notes='补货：少于 1 卷')  # at threshold, not low -> ok
    make(client, location, name='一本书', category='书籍与资料/书籍', quantity=1, precision='exact', unit='本')
    attention = listing(client)
    assert attention['items'] == []
    everything = listing(client, filter='all')
    assert [row['id'] for row in everything['items']] == [tracked['id']]
    assert everything['items'][0]['status'] == ['ok']


def test_category_filter_and_invalid_params(client):
    location = box(client)
    make(client, location, name='焊锡', quantity=0.2, precision='estimate', unit='卷',
         notes='补货：少于 1 卷')
    assert len(listing(client, category='电子工具与耗材')['items']) == 1
    assert listing(client, category='书籍')['items'] == []
    assert client.get('/api/consumables', query_string={'days': '0'}).status_code == 400
    assert client.get('/api/consumables', query_string={'days': 'x'}).status_code == 400
    assert client.get('/api/consumables', query_string={'filter': 'nope'}).status_code == 400
