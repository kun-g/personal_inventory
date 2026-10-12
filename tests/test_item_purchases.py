"""Item purchase facts and order-line links stay out of stock quantity, place and condition."""
from copy import deepcopy
import json
from pathlib import Path
import uuid

import anyio
import httpx
import pytest

from inventory.context import Context
from inventory.errors import DomainError
from inventory.operations import apply
from inventory.purchases.facts import ARCHIVED_SOURCE, GIFT_COST_REASON, MULTI_LINE_REASON, MULTI_QUANTITY_REASON, SHARED_LINK_REASON
from inventory.purchases.links import DecidePurchaseLink
from inventory.purchases.service import ImportReferences
from inventory_mcp import InventoryClient, create_server
from manage import backup, restore
from stock_helpers import current_item, make_item
from test_app import H, app, client, location, uid
from test_candidate_merge import payload as merge_payload, setup, submit
from test_purchase_references import report
from test_stock_moves import destination, move


def paid(number='100', platform='jd', sku='900', ordered=1, **kwargs):
    data = report(number=number, platform=platform, sku=sku, **kwargs)
    order = data['source_orders'][0]
    order.update(shop='示例店', paid_at='2026-01-02',
                 money={'currency': 'CNY', 'page_total': '1000.00', 'page_reduction': '200.00'},
                 payment={'goods_total': '1000.00', 'discount_total': '200.00',
                          'stored_value_payment': '800.00', 'cash_remainder': '0.00',
                          'order_payment_total': '800.00'})
    data['items'][0]['quantity'] = {'ordered': ordered, 'unit': '个'}
    return data


def ingest(app, data, root='/tmp/synthetic-evidence'):
    with app.app_context():
        return apply(Context(app.db(), actor='cli', data_dir=app.config['DATA_DIR']),
                     ImportReferences({'report': data, 'evidence_root': root, 'operation_id': uid()})).value


def purchases(client, item):
    response = client.get(f"/api/items/{item['id']}/purchases")
    assert response.status_code == 200, response.json
    return response.json


def link(client, item, line_id, action='confirm', version=0, reason='核对合成订单', source='match', **extra):
    body = dict(operation_id=uid(), version=version, line_id=line_id, action=action,
                reason=reason, source=source, **extra)
    response = client.post(f"/api/items/{item['id']}/purchase-links", headers=H, json=body)
    response.request_json = body
    return response


def stock(client, item):
    row = current_item(client, item)
    return row['quantity'], row['location_id'], row['condition'], row['version']


def test_payment_breakdown_keeps_known_zero_and_does_not_touch_stock(app, client, location):
    ingest(app, paid())
    item = make_item(client, location, name='示例牌存储器 XY-100', model='XY-100', quantity=3)
    before = stock(client, item)
    created = link(client, item, 'jd:100:main')
    assert created.status_code == 200, created.json
    assert stock(client, item) == before
    view = created.json
    record = view['records'][0]
    amounts = record['display']['amounts']
    assert amounts['order_amount']['text'] == '1000.00' and amounts['order_amount']['scope'] == '订单口径'
    assert amounts['line_amount']['text'] == '1000.00' and amounts['line_amount']['currency'] == 'CNY'
    assert amounts['discount']['text'] == '200.00'
    assert amounts['actual_payment']['text'] == '800.00' and amounts['actual_payment']['known']
    paid_by = {row['label']: row for row in record['display']['payments']}
    assert paid_by['E卡']['text'] == '800.00' and paid_by['现金']['text'] == '0.00' and paid_by['现金']['known']
    assert view['links'][0]['status_label'] == '已确认'
    assert view['suggestions'] == []
    same = client.post(f"/api/items/{item['id']}/purchase-links", headers=H, json=created.request_json)
    assert same.status_code == 200 and same.headers['X-Inventory-Replayed'] == 'true'
    assert same.json['records'] == created.json['records']


def test_unknown_amount_is_not_shown_as_zero_and_explicit_zero_is_kept(client, location):
    item = make_item(client, location, name='旧充电器')
    before = stock(client, item)
    body = dict(operation_id=uid(), version=0, reason='补录没有订单的旧物品',
                changes={'platform': 'jd', 'order_number': '旧单', 'shop': '示例店', 'purchased_at': '2020-05-01'})
    created = client.post(f"/api/items/{item['id']}/purchases", headers=H, json=body)
    assert created.status_code == 201, created.json
    record = created.json['records'][0]
    assert record['display']['amounts']['actual_payment']['text'] == '未知'
    assert record['display']['amounts']['actual_payment']['value'] is None
    assert record['display']['payments'] == []
    assert stock(client, item) == before
    recorded = client.put(f"/api/items/{item['id']}/purchases/{record['id']}", headers=H, json=dict(
        operation_id=uid(), version=record['version'], reason='现金实付为零',
        changes={'actual_payment': '0', 'payments': [{'method': 'cash', 'label': '现金', 'value': '0'}]}))
    assert recorded.status_code == 200, recorded.json
    updated = recorded.json['records'][0]
    assert updated['display']['amounts']['actual_payment']['text'] == '0.00'
    assert updated['display']['amounts']['actual_payment']['source'] == 'manual'
    assert updated['display']['payments'][0]['text'] == '0.00'
    conflict = client.put(f"/api/items/{item['id']}/purchases/{record['id']}", headers=H, json=dict(
        operation_id=uid(), version=record['version'], reason='过期版本', changes={'shop': '另一家'}))
    assert conflict.status_code == 409 and conflict.json['code'] == 'version_conflict'
    history_id = next(row['id'] for row in recorded.json['history'] if row['entity_id'] == record['id'])
    reverted = client.post(f"/api/items/{item['id']}/purchases/{record['id']}/revert", headers=H, json=dict(
        operation_id=uid(), version=updated['version'], history_id=history_id, reason='撤销金额'))
    assert reverted.status_code == 200, reverted.json
    restored = reverted.json['records'][0]
    assert restored['display']['amounts']['actual_payment']['text'] == '未知'
    assert restored['active']


def test_gift_multi_line_quantity_refund_and_service_are_not_priced_as_this_item(app, client, location):
    gift = paid()
    gift['items'][0]['acquisition'] = {'kind': 'gift_with_purchase', 'parent_item_id': 'jd:100:main',
                                       'basis': [{'type': 'note', 'detail': '随单赠品'}]}
    gift['items'][0]['cost_basis'] = GIFT_COST_REASON
    ingest(app, gift)
    item = make_item(client, location, name='赠品')
    gifted = link(client, item, 'jd:100:main')
    assert gifted.status_code == 200, gifted.json
    amount = gifted.json['records'][0]['display']['amounts']['line_amount']
    assert amount['text'] == '未知' and amount['unknown_reason'] == GIFT_COST_REASON
    assert gifted.json['records'][0]['display']['amounts']['actual_payment']['value'] is None

    several = paid(number='200')
    extra = deepcopy(several['items'][0])
    extra['id'] = 'jd:200:extra'
    extra['name'] = '另一件商品'
    extra['properties'] = {'商品编号': '901'}
    several['items'].append(extra)
    ingest(app, several)
    multi = link(client, item, 'jd:200:main', version=0)
    assert multi.json['records'][1]['display']['amounts']['line_amount']['unknown_reason'] == MULTI_LINE_REASON
    assert multi.json['records'][1]['display']['amounts']['order_amount']['text'] == '1000.00'

    counted = paid(number='201', ordered=2)
    ingest(app, counted)
    many = link(client, item, 'jd:201:main')
    assert many.json['records'][-1]['display']['amounts']['actual_payment']['unknown_reason'] == MULTI_QUANTITY_REASON

    refunded = paid(number='300')
    refunded['source_orders'][0]['status'] = '退款成功'
    ingest(app, refunded)
    refused = link(client, item, 'jd:300:main')
    assert refused.status_code == 400 and '退款' in refused.json['error']

    service = paid(number='301')
    service['items'][0]['name'] = 'PLUS京典年卡'
    ingest(app, service)
    blocked = link(client, item, 'jd:301:main')
    assert blocked.status_code == 400 and '服务或权益' in blocked.json['error']


def test_platforms_repeat_purchases_archive_and_manual_edits_survive_reimport(app, client, location):
    ingest(app, paid())
    ingest(app, paid(platform='taobao', number='100', sku='900'))
    ingest(app, paid(number='101', sku='900'))
    first = make_item(client, location, name='第一次', model='XY-100')
    second = make_item(client, location, name='第二次', model='XY-100')
    assert link(client, first, 'jd:100:main').status_code == 200
    assert link(client, second, 'jd:101:main').status_code == 200
    assert link(client, second, 'taobao:100:main').status_code == 200
    assert [row['line_id'] for row in purchases(client, first)['links']] == ['jd:100:main']
    taobao = client.get('/api/purchase-lines/taobao:100:main/items')
    assert taobao.status_code == 200 and [row['item_id'] for row in taobao.json['items']] == [second['id']]
    jd = client.get('/api/purchase-lines/jd:100:main/items')
    assert [row['item_id'] for row in jd.json['items']] == [first['id']]

    shared = link(client, second, 'jd:100:main')
    assert shared.status_code == 200, shared.json
    first_amount = purchases(client, first)['records'][0]['display']['amounts']['line_amount']
    second_amount = next(row for row in purchases(client, second)['records'] if row['line_id'] == 'jd:100:main')
    assert first_amount['unknown_reason'] == SHARED_LINK_REASON
    assert second_amount['display']['amounts']['line_amount']['unknown_reason'] == SHARED_LINK_REASON

    record = purchases(client, first)['records'][0]
    edited = client.put(f"/api/items/{first['id']}/purchases/{record['id']}", headers=H, json=dict(
        operation_id=uid(), version=record['version'], reason='人工改了店铺', changes={'shop': '人工店铺'}))
    assert edited.status_code == 200
    revised = paid()
    revised['source_orders'][0]['shop'] = '补采店铺'
    revised['items'][0]['name'] = '补采后的名称'
    ingest(app, revised)
    kept = purchases(client, first)
    assert len(kept['links']) == 1 and kept['links'][0]['status'] == 'confirmed'
    document = kept['records'][0]['document']
    assert document['shop']['value'] == '人工店铺' and document['shop']['source'] == 'manual'
    assert document['line_label']['value'] == '补采后的名称' and document['line_label']['source'] == 'order'
    again = ingest(app, revised)
    assert again['lines_unchanged'] == 1
    assert len(purchases(client, first)['links']) == 1

    replaced = paid()
    replaced['items'][0]['id'] = 'jd:100:replacement'
    ingest(app, replaced)
    archived = purchases(client, first)['links'][0]
    assert archived['line_id'] == 'jd:100:main' and archived['source_note'] == ARCHIVED_SOURCE
    corrected = link(client, first, 'jd:100:main', action='correct', version=archived['version'],
                     replacement_line_id='jd:100:replacement', reason='改绑到新条目', source='manual')
    assert corrected.status_code == 200, corrected.json
    assert corrected.json['links'][0]['line_id'] == 'jd:100:replacement'
    assert corrected.json['links'][0]['status'] == 'confirmed'
    version = next(row['version'] for row in purchases(client, second)['links'] if row['line_id'] == 'jd:101:main')
    unlinked = link(client, second, 'jd:101:main', action='unlink', version=version,
                    reason='解绑重复关联', source='manual')
    assert unlinked.status_code == 200
    detached = next(row for row in unlinked.json['links'] if row['line_id'] == 'jd:101:main')
    assert detached['status_label'] == '已解绑'
    assert all(not row['active'] or row['line_id'] != 'jd:101:main' for row in unlinked.json['records'])


def test_backup_restores_purchase_facts_links_and_evidence(app, client, location, tmp_path):
    root = tmp_path / 'capture'
    (root / 'details').mkdir(parents=True)
    (root / 'details' / 'order.json').write_text('{"synthetic":true}', encoding='utf-8')
    ingest(app, paid(), root=str(root))
    item = make_item(client, location, name='带证据', model='XY-100')
    assert link(client, item, 'jd:100:main').status_code == 200
    stored = app.config['DATA_DIR'] / 'purchase-evidence' / 'details' / 'order.json'
    assert stored.read_text(encoding='utf-8') == '{"synthetic":true}'
    archive = backup(app.config['DATA_DIR'], tmp_path / 'backup.zip')
    restored = restore(archive, tmp_path / 'restored')
    assert (restored / 'purchase-evidence' / 'details' / 'order.json').read_text(encoding='utf-8') == '{"synthetic":true}'
    from inventory.db import connect
    from contextlib import closing
    with closing(connect(restored / 'inventory.sqlite3', readonly=True)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM item_purchase_links').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM item_purchases WHERE active=1').fetchone()[0] == 1
        document = json.loads(conn.execute('SELECT document FROM purchase_orders').fetchone()[0])
        assert 'details/order.json' not in document['evidence_files']
        assert document['evidence_files'] == ['purchase-evidence/details/order.json']
        assert document['evidence_root'] == 'purchase-evidence'


def test_split_does_not_copy_amounts_and_merge_keeps_the_link(app, client, location):
    ingest(app, paid(ordered=1))
    item = make_item(client, location, name='可拆分', model='XY-100', quantity=4)
    assert link(client, item, 'jd:100:main').status_code == 200
    source_record = purchases(client, item)['records'][0]['display']['amounts']['actual_payment']['text']
    moved = move(client, current_item(client, item), destination(client), 1)
    assert moved.status_code == 200, moved.json
    target = moved.json['target']
    assert purchases(client, target)['records'] == []
    assert purchases(client, target)['split_origin']['copied_amounts'] is False
    assert purchases(client, target)['split_origin']['source_item_id'] == item['id']
    assert purchases(client, item)['records'][0]['display']['amounts']['actual_payment']['text'] == source_record
    assert len(purchases(client, item)['links']) == 1

    merged_item, batch = setup(client, location)
    assert link(client, merged_item, 'jd:100:main').status_code == 200
    before = purchases(client, merged_item)
    response = submit(client, batch, merge_payload(merged_item, batch))
    assert response.status_code == 200, response.json
    after = purchases(client, merged_item)
    assert len(after['records']) == len(before['records']) == 1
    assert after['records'][0]['id'] == before['records'][0]['id']
    assert after['records'][0]['display']['amounts']['actual_payment']['text'] == before['records'][0]['display']['amounts']['actual_payment']['text']
    assert response.json['item']['quantity'] == merged_item['quantity']


def test_direct_apply_and_mcp_round_trip(app, client, location):
    ingest(app, paid())
    item = make_item(client, location, name='示例牌存储器 XY-100', model='XY-100')
    with app.app_context():
        with pytest.raises(DomainError, match='关联动作只能是'):
            apply(Context(app.db(), actor='cli'), DecidePurchaseLink({
                'item_id': item['id'], 'line_id': 'jd:100:main', 'action': 'invent', 'version': 0,
                'reason': '无效动作', 'operation_id': uid()}))
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.WSGITransport(app))

    async def workflow():
        server = create_server(inventory)

        async def invoke(name, **arguments):
            result = await server.call_tool(name, arguments)
            content = result[0] if not hasattr(result, 'content') else result.content[0]
            if getattr(result, 'isError', False):
                raise AssertionError(content)
            return json.loads(content.text)

        created = await invoke('record_item_purchase', item_id=item['id'], changes={'order_number': '手工-1', 'platform': 'jd'},
                               reason='补录', request_key='record-1')
        assert created['replayed'] is False
        assert created['result']['records'][-1]['document']['order_number']['source'] == 'manual'
        decided = await invoke('decide_purchase_link', item_id=item['id'], line_id='jd:100:main', action='confirm',
                               reason='确认候选', request_key='link-1', source='match')
        assert any(row['status'] == 'confirmed' for row in decided['result']['links'])
        listed = await invoke('list_purchase_line_items', line_id='jd:100:main')
        assert listed['items'][0]['item_id'] == item['id']
        viewed = await invoke('get_item_purchases', item_id=item['id'])
        assert viewed['item_id'] == item['id']
        manual = next(row for row in viewed['records'] if row['line_id'] is None)
        history_id = next(row['id'] for row in viewed['history'] if row['entity_id'] == manual['id'])
        undone = await invoke('revert_item_purchase', item_id=item['id'], purchase_id=manual['id'],
                              history_id=history_id, reason='撤销补录', request_key='revert-1')
        assert all(row['id'] != manual['id'] or not row['active'] for row in undone['result']['records'])

    anyio.run(workflow)
    inventory.close()
