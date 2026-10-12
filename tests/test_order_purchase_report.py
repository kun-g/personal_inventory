import json
from pathlib import Path

import pytest

from scripts.order_intake.purchases import normalize_purchases
from scripts.order_intake.purchase_report import build, jd_observations


def source(number='10001', platform='jd', total='0'):
    return {'platform': platform, 'platform_name': platform, 'order_number': number,
            'title': '示例物品', 'money': {'page_total': total, 'currency': 'CNY'},
            'evidence_files': []}


def test_zero_total_does_not_imply_gift_free_cost_or_ownership():
    r = normalize_purchases([source()], {})
    item = r['items'][0]
    assert r['source_orders'][0]['money']['page_total'] == '0.00'
    assert item['acquisition']['kind'] == 'unknown'
    assert item['allocated_cost'] is None
    assert item['quantity'] == {'ordered': None, 'unit': None, 'on_hand': None}
    assert item['model'] is None
    assert not r['coverage']['all_history_complete']


def test_split_gift_is_linked_without_turning_package_contents_into_stock():
    reviews = {
        'jd:10001': {'items': [{'key': 'main', 'name': '主商品', 'acquisition': {'kind': 'purchase'}}]},
        'jd:10002': {'items': [{'key': 'kit', 'name': '耗材套装', 'ordered_quantity': 1, 'unit': '套',
                               'package_contents': ['清洁液 × 3', '除垢剂 × 1'],
                               'acquisition': {'kind': 'gift_with_purchase', 'parent_item_id': 'jd:10001:main',
                                               'basis': [{'type': 'user_confirmed'}]}}]},
    }
    r = normalize_purchases([source(), source('10002')], reviews)
    gift = r['items'][1]
    assert gift['acquisition']['group_id'] == 'jd:10001:main'
    assert gift['quantity']['ordered'] == 1
    assert gift['quantity']['on_hand'] is None
    assert gift['allocated_cost'] is None
    assert len(r['items']) == 2


def test_nonphysical_entitlement_retains_source_but_creates_no_item():
    r = normalize_purchases([source()], {'jd:10001': {'record_kind': 'nonphysical',
        'nonphysical_kind': 'subsidy_entitlement', 'exclusion_reason': '没有新增实物',
        'related_source_order_id': 'jd:10099'}})
    assert not r['items']
    assert len(r['source_orders']) == len(r['excluded_records']) == 1
    assert r['excluded_records'][0]['related_source_order_id'] == 'jd:10099'


def test_cross_platform_ids_and_multiple_items_do_not_duplicate_order_total_as_cost():
    r = normalize_purchases([source(total='123'), source(platform='taobao', total='45')],
                            {'jd:10001': {'items': [{'key': 'a'}, {'key': 'b'}]}})
    assert len(r['items']) == 3
    assert len({i['id'] for i in r['items']}) == 3
    assert all(i['allocated_cost'] is None for i in r['items'])


@pytest.mark.parametrize('acquisition', [
    {'kind': 'gift'},
    {'kind': 'gift_with_purchase', 'parent_item_id': 'jd:absent:x', 'basis': [{'type': 'source'}]},
    {'kind': 'gift_with_purchase', 'parent_item_id': 'jd:10001:a', 'basis': [{'type': 'source'}]},
])
def test_unsubstantiated_gifts_missing_parents_and_cycles_are_rejected(acquisition):
    with pytest.raises(ValueError):
        normalize_purchases([source()], {'jd:10001': {'items': [{'key': 'a', 'acquisition': acquisition}]}})


def line(text, x, y):
    return {'text': text, 'box': [x, y, 100, 25]}


def fixture(tmp_path, rows):
    root = tmp_path / 'details'
    root.mkdir()
    (root / 'details.json').write_text(json.dumps({'orders': [
        {'fields': {'number': '10001', 'amount': '999', 'placedAt': '2026.10.01 12:34:56'},
         'detailImages': ['detail-000001.jpg'], 'snapshotImages': [], 'listStatus': '完成'}]}))
    (root / 'detail-000001.ocr.json').write_text(json.dumps({'width': 692, 'height': 1524, 'lines': rows}))
    return root


def test_adapter_reextracts_total_separately_from_discount_ignoring_legacy_amount(tmp_path):
    root = fixture(tmp_path, [line('实付款', 44, 570), line('共减¥123.4 合计¥0>', 370, 570)])
    s = jd_observations(root)[0]
    assert s['money']['page_total'] == '0.00'
    assert s['money']['page_reduction'] == '123.40'
    assert s['ordered_at'] == '2026-10-01 12:34:56'


def test_conflicting_totals_are_not_silently_resolved(tmp_path):
    root = fixture(tmp_path, [line('实付¥0', 44, 400), line('实付¥50', 44, 600)])
    s = jd_observations(root)[0]
    assert s['money_conflict']
    assert s['money'].get('page_total') is None


def test_adapter_excludes_explicit_entitlement_page_but_not_phone_promotion(tmp_path):
    rows = [line('京东延保订单', 260, 190), line('示例手机回购补贴', 44, 338),
            line('由订单10099 免费赠送', 44, 438), line('补贴奖励', 44, 630)]
    root = fixture(tmp_path, rows)
    r = normalize_purchases(jd_observations(root), {})
    assert not r['items']
    assert r['excluded_records'][0]['related_source_order_id'] == 'jd:10099'
    rows[0]['text'] = '订单详情'
    (root / 'detail-000001.ocr.json').write_text(json.dumps({'width': 692, 'height': 1524, 'lines': rows}))
    assert len(normalize_purchases(jd_observations(root), {})['items']) == 1


def test_report_is_escaped_compact_and_does_not_export_raw_ocr_addresses(tmp_path):
    root = fixture(tmp_path, [line('实付¥0', 44, 400), line('私人收货地址不得导出', 44, 1000)])
    review = tmp_path / 'review.json'
    review.write_text(json.dumps({'orders': {'jd:10001': {'source': {'title': '<script>bad()</script>'},
        'items': [{'key': 'main', 'name': '<script>bad()</script>', 'brand': '示例品牌'}]}}}))
    out = tmp_path / 'report'
    r = build(root, review, out)
    page = (out / 'index.html').read_text()
    assert '<script>bad()</script>' not in page
    assert '&lt;script&gt;bad()&lt;/script&gt;' in page
    assert '私人收货地址不得导出' not in (out / 'report.json').read_text()
    assert not r['inventory_imported']
    assert r['items'][0]['brand'] == '示例品牌'
