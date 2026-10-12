"""Purchase evidence never asserts stock; updates and suggestions remain reviewable."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

from inventory.context import Context
from inventory.db import connect, migrate
from inventory.errors import DomainError
from inventory.operations import apply
from inventory.purchases.service import (ImportReferences, CorrectReference, preview_import,
                                         match_references, get_reference, reference_stats)
from purchase_references import import_report


def report(platform='jd', number='100', sku='900', model='XY-100', brand='示例牌'):
    source = platform + ':' + number
    return {'schema_version': 2, 'source_orders': [{'id': source, 'platform': platform,
        'order_number': number, 'title': '示例牌存储器 XY-100', 'status': '已完成',
        'capture_status': 'detail', 'evidence_files': ['details/order.json'],
        'payment': {'cash_remainder': '0.00', 'stored_value_payment': '100.00', 'order_payment_total': '100.00'},
        'address': '不可进入参考资料', 'phone': '不可进入参考资料',
        'detail_url': 'https://example.test/?PassKey=secret', 'raw_html': 'private'}],
        'items': [{'id': source + ':main', 'source_order_id': source, 'name': '示例牌存储器 XY-100',
                   'brand': brand, 'model': model, 'properties': {'商品编号': sku},
                   'selected_variant': '黑色 256GB', 'quantity': {'ordered': 2, 'on_hand': 2, 'unit': '个'},
                   'acquisition': {'kind': 'purchase'}, 'category': '商城分类/限时抢购',
                   'field_evidence': {'model': {'file': 'web/products/900.json'}},
                   'evidence': [{'type': 'text', 'file': 'details/order.json'}]}], 'excluded_records': []}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'inventory.sqlite3'
    migrate(path)
    with closing(connect(path)) as conn:
        yield conn


def ingest(db, data=None, **kwargs):
    return apply(Context(db, actor='cli'), ImportReferences({'report': data or report(),
        'evidence_root': '/private/evidence', **kwargs})).value


def test_import_repeat_privacy_payment_and_no_stock(db):
    first = ingest(db)
    assert (first['orders_added'], first['lines_added']) == (1, 1)
    before = db.execute('SELECT COUNT(*) FROM purchase_reference_history').fetchone()[0]
    second = ingest(db)
    assert second['orders_unchanged'] == second['lines_unchanged'] == 1
    assert db.execute('SELECT COUNT(*) FROM purchase_reference_history').fetchone()[0] == before
    assert db.execute('SELECT COUNT(*) FROM items').fetchone()[0] == 0
    row = get_reference(db, 'jd:100:main')
    assert row['quantity'] == {'ordered': 2, 'unit': '个'}
    assert row['source']['payment']['order_payment_total'] == '100.00'
    serialized = json.dumps(row)
    assert all(word not in serialized for word in ('PassKey', 'phone', 'address', 'raw_html', 'on_hand'))


def test_partial_import_keeps_other_orders_and_platforms_distinct(db):
    ingest(db)
    ingest(db, report(platform='taobao'))
    assert reference_stats(db)['orders'] == reference_stats(db)['active_lines'] == 2
    result = match_references(db, {'platform': 'jd', 'sku': '900'})
    assert [c['reference_id'] for c in result['candidates']] == ['jd:100:main']
    with pytest.raises(DomainError, match='平台'):
        match_references(db, {'sku': '900'})


def test_failed_import_rolls_back_all_rows(db):
    ingest(db)
    changed = report(sku='DIFFERENT')
    changed['source_orders'][0]['shop'] = 'should roll back'
    with pytest.raises(DomainError, match='SKU'):
        ingest(db, changed)
    assert get_reference(db, 'jd:100:main')['source']['shop'] is None
    invalid = report()
    invalid['items'].append(deepcopy(invalid['items'][0]))
    with pytest.raises(DomainError):
        ingest(db, invalid)
    assert reference_stats(db)['active_lines'] == 1


def test_correction_survives_recapture_and_replay_is_idempotent(db):
    ingest(db)
    payload = {'id': 'jd:100:main', 'version': 1, 'changes': {'model': 'XY-100-Pro'},
               'reason': '用户核对实物标签', 'operation_id': str(uuid.uuid4())}
    first = apply(Context(db, actor='cli'), CorrectReference(payload))
    replay = apply(Context(db, actor='cli'), CorrectReference(payload))
    assert first.value == replay.value and replay.replayed
    updated = report(model='XY-100-New')
    ingest(db, updated)
    row = get_reference(db, 'jd:100:main')
    assert row['model'] == 'XY-100-Pro'
    assert row['imported']['model'] == 'XY-100-New'
    assert row['version'] == 3
    with pytest.raises(DomainError, match='已更新'):
        apply(Context(db, actor='cli'), CorrectReference(dict(payload, operation_id=str(uuid.uuid4()))))
    reset = dict(payload, version=3, operation_id=str(uuid.uuid4()), changes={'model': None})
    assert apply(Context(db, actor='cli'), CorrectReference(reset))['model'] == 'XY-100-New'


def test_property_correction_is_not_overridden_by_historical_selection(db):
    data = report()
    data['items'][0]['properties']['接口'] = 'USB-C'
    ingest(db, data)
    apply(Context(db, actor='cli'), CorrectReference({'id': 'jd:100:main', 'version': 1,
          'changes': {'properties': {'容量': '512GB'}}, 'reason': '核对后修正规格',
          'operation_id': str(uuid.uuid4())}))
    ingest(db, data)
    ref = get_reference(db, 'jd:100:main')
    assert ref['properties']['商品编号'] == '900'
    match = match_references(db, {'model': 'XY-100', 'properties': {'容量': '512GB'}})['candidates'][0]
    assert match['conflicts'] == []
    query = match_references(db, {'model': 'XY-100'})['candidates'][0]
    assert query['suggestions']['properties']['value']['容量'] == '512GB'
    assert query['suggestions']['properties']['source']['fields']['容量']['kind'] == 'reference_correction'
    assert query['suggestions']['properties']['source']['fields']['接口']['kind'] == 'current_product_page'


def test_replacing_line_retires_old_row_but_keeps_correction_history(db):
    ingest(db)
    revised = report()
    revised['items'][0]['id'] = 'jd:100:corrected-line'
    result = ingest(db, revised)
    assert result['lines_retired'] == 1
    assert not get_reference(db, 'jd:100:main')['active']
    found = match_references(db, {'model': 'XY-100'})
    assert [c['reference_id'] for c in found['candidates']] == ['jd:100:corrected-line']
    assert db.execute('SELECT COUNT(*) FROM purchase_reference_history').fetchone()[0] == 4


def test_list_only_reimport_does_not_downgrade_details(db):
    ingest(db)
    older = report()
    older['source_orders'][0]['capture_status'] = 'list_only'
    older['items'][0].update(id='jd:100:draft', model=None)
    ingest(db, older)
    assert reference_stats(db)['active_lines'] == 1
    row = get_reference(db, 'jd:100:main')
    assert row['active'] and row['model'] == 'XY-100'
    assert row['source']['capture_status'] == 'detail'


def test_matching_reports_conflict_and_never_suggests_quantity(db):
    ingest(db)
    exact = match_references(db, {'brand': '示例牌', 'model': 'XY-100', 'properties': {'capacity': '256GB'}})
    candidate = exact['candidates'][0]
    assert candidate['match_quality'] == 'strong' and not candidate['conflicts']
    assert candidate['requires_confirmation'] and not exact['automatic_match']
    assert all(k not in candidate['suggestions'] for k in ('quantity', 'on_hand', 'location', 'condition'))
    bad = match_references(db, {'model': 'XY-100', 'properties': {'容量': '512GB'}})['candidates'][0]
    assert bad['match_quality'] == 'conflicting'
    assert bad['conflicts'] == [{'field': '容量', 'observed': '512GB', 'reference': '256gb'}]
    assert bad['suggestions'] == {}


def test_model_conflict_not_overridden_by_title_similarity(db):
    ingest(db)
    result = match_references(db, {'query': '示例牌 存储器', 'model': 'XY-200'})
    assert result['candidates'][0]['conflicts'][0]['field'] == 'model'
    assert not result['candidates'][0]['suggestions']


def test_title_only_hit_is_weak_and_current_product_origin_is_visible(db):
    ingest(db)
    candidate = match_references(db, {'query': '存储器'})['candidates'][0]
    assert candidate['match_quality'] == 'weak'
    assert candidate['suggestions']['model']['source']['kind'] == 'current_product_page'
    assert candidate['suggestions'].get('category', {}).get('value') != '商城分类/限时抢购'
    assert match_references(db, {'query': '不存在的咖啡机'})['candidates'] == []


def test_model_numbers_require_boundaries(db):
    data = report(model=None)
    data['items'][0]['name'] = '测试线缆 505030A'
    ingest(db, data)
    assert match_references(db, {'model': '50503'})['candidates'] == []


def test_compatibility_words_do_not_turn_headphones_into_phone_candidate(db):
    phone = report(model='iPhone 18 Pro Max', brand='Apple')
    phone['items'][0]['name'] = 'Apple iPhone 18 Pro Max'
    ingest(db, phone)
    headphones = report(number='101', model='AirPods Pro', brand='Apple')
    headphones['items'][0]['name'] = 'Apple AirPods Pro 耳机 适用iPhone/iPad'
    ingest(db, headphones)
    result = match_references(db, {'query': 'iPhone 18 Pro Max', 'properties': {'容量': '512GB'}})
    assert result['candidate_count'] == 1
    assert result['candidates'][0]['reference_id'] == 'jd:100:main'
    assert result['candidates'][0]['match_quality'] == 'conflicting'


def test_sibling_order_title_is_not_line_identity_evidence(db):
    data = report(model=None)
    data['items'][0].update(name='运费险', raw_title='示例牌存储器 XY-100；运费险',
                            selected_variant='最高赔付25元/单')
    ingest(db, data)
    assert match_references(db, {'model': 'XY-100'})['candidate_count'] == 0
    result = match_references(db, {'query': '运费险'})
    assert not result['candidates'] and result['excluded_count'] == 1
    assert not result['excluded'][0]['suggestions']


@pytest.mark.parametrize('generic,title', [('袜子', '其他品牌袜子'), ('鼠标', '其他品牌鼠标'),
                                          ('鞋子', '旅行鞋子收纳袋')])
def test_generic_inventory_model_does_not_anchor_unrelated_product(db, generic, title):
    data = report(model=None)
    data['items'][0]['name'] = title
    ingest(db, data)
    result = match_references(db, {'name': '不同的完整商品名称', 'model': generic})
    assert result['candidates'] == []


def test_generation_must_match_and_generic_catalogue_model_is_not_a_conflict(db):
    old = report(model=None)
    old['items'][0]['name'] = '示例牌 MX Master 3 无线鼠标'
    ingest(db, old)
    new = report(number='101', model='鼠标')
    new['items'][0]['name'] = '示例牌 MX Master 4 无线鼠标'
    ingest(db, new)
    result = match_references(db, {'name': '示例牌 MX Master 4 鼠标', 'model': 'MX Master 4（M/N X123）'})
    assert result['candidate_count'] == 1
    candidate = result['candidates'][0]
    assert candidate['reference_id'] == 'jd:101:main'
    assert candidate['conflicts'] == [] and candidate['unverified_fields'] == ['model']
    assert 'model' not in candidate['suggestions']


def test_compatibility_fragment_cannot_match_tablet_identity(db):
    data = report(model=None)
    data['items'][0].update(name='Apple Pencil 第二代 适用于 iPad Pro 11 英寸',
                            selected_variant='Pencil二代(适用iPad Pro)')
    ingest(db, data)
    assert not match_references(db, {'name': 'iPad Pro', 'model': 'iPad Pro 11英寸'})['candidates']
    # The same accessory remains discoverable by its own identity.
    assert match_references(db, {'query': 'Apple Pencil'})['candidate_count'] == 1


@pytest.mark.parametrize('device,accessory', [('MacBook Air M4', 'MacBook Air M4 透明键盘膜'),
                                             ('烘干机', '烘干机排水管三通接头')])
def test_accessories_without_compatibility_marker_are_separate(db, device, accessory):
    data = report(model=None)
    data['items'][0]['name'] = accessory
    ingest(db, data)
    result = match_references(db, {'name': device})
    assert not result['candidates'] and result['excluded_count'] == 1
    assert not result['excluded'][0]['suggestions']
    assert match_references(db, {'query': accessory})['candidate_count'] == 1


def test_family_model_remains_unverified_instead_of_contradicting_fuller_model(db):
    data = report(model='MacBook Air')
    data['items'][0]['name'] = 'Apple MacBook Air M4 32GB'
    ingest(db, data)
    result = match_references(db, {'name': 'MacBook Air M4', 'model': 'MacBook Air M4 32G'})
    candidate = result['candidates'][0]
    assert not candidate['conflicts']
    assert 'model' in candidate['unverified_fields']
    assert candidate['match_quality'] != 'strong'


def test_historical_color_keeps_specific_shade(db):
    data = report()
    data['items'][0]['selected_variant'] = '天蓝色'
    ingest(db, data)
    candidate = match_references(db, {'model': 'XY-100', 'properties': {'颜色': '天蓝色'}})['candidates'][0]
    assert candidate['conflicts'] == []
    candidate = match_references(db, {'model': 'XY-100'})['candidates'][0]
    assert candidate['suggestions']['properties']['value']['颜色'] == '天蓝色'


@pytest.mark.parametrize('status,title', [('已取消', '示例牌存储器 XY-100'),
                                        ('退款成功', '示例牌存储器 XY-100'),
                                        ('已完成', 'PLUS京典年卡')])
def test_cancelled_refunded_and_service_records_are_separate(db, status, title):
    data = report()
    data['source_orders'][0]['status'] = status
    data['items'][0]['name'] = title
    ingest(db, data)
    result = match_references(db, {'model': 'XY-100'})
    assert result['candidates'] == [] and result['excluded_count'] == 1
    assert result['excluded'][0]['suggestions'] == {}


def test_gift_and_historical_selection_preserved(db):
    data = report()
    data['items'][0]['acquisition'] = {'kind': 'gift_with_purchase', 'parent_item_id': 'jd:other:main',
                                      'basis': [{'type': 'user_confirmed', 'detail': '用户说明'}]}
    data['items'][0]['properties']['容量'] = '512GB'  # Current page differs from historical selection.
    data['items'][0]['field_evidence']['brand'] = '订单快照和用户说明'
    ingest(db, data)
    ref = get_reference(db, 'jd:100:main')
    assert ref['allocated_cost'] is None and ref['acquisition']['basis']
    match = match_references(db, {'model': 'XY-100', 'properties': {'容量': '256GB'}})['candidates'][0]
    assert not match['conflicts'] and match['acquisition']['kind'] == 'gift_with_purchase'
    assert match['suggestions']['brand']['source']['evidence']['detail'] == '订单快照和用户说明'
    without_specs = match_references(db, {'model': 'XY-100'})['candidates'][0]
    assert without_specs['suggestions']['properties']['value']['容量'] == '256gb'


def test_preview_and_query_cli_are_read_only(tmp_path, db):
    missing = tmp_path / 'not-created'
    root = tmp_path / 'evidence'; root.mkdir()
    file = tmp_path / 'report.json'; file.write_text(json.dumps(report()))
    assert import_report(missing, file, root)['lines_added'] == 1
    assert not missing.exists()
    ingest(db)
    before = (tmp_path / 'inventory.sqlite3').read_bytes()
    completed = subprocess.run([sys.executable, 'manage.py', 'purchase-match', '--data', str(tmp_path),
                                '--model', 'XY-100'], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)['candidate_count'] == 1
    assert (tmp_path / 'inventory.sqlite3').read_bytes() == before


def test_unsafe_evidence_path_and_unknown_correction_are_rejected(db):
    data = report()
    data['items'][0]['evidence'][0]['file'] = '../outside'
    with pytest.raises(DomainError, match='相对路径'):
        ingest(db, data)
    ingest(db)
    for changes in ({'quantity': 10}, {'category': '不在分类表'}, {'properties': {'商品编号': 'other'}}):
        with pytest.raises(DomainError):
            apply(Context(db, actor='cli'), CorrectReference({'id': 'jd:100:main', 'version': 1,
                'changes': changes, 'reason': '测试', 'operation_id': str(uuid.uuid4())}))


def test_import_operation_receipt_and_all_historical_purchases_remain(db):
    op = str(uuid.uuid4())
    ingest(db, operation_id=op)
    command = ImportReferences({'report': report(), 'evidence_root': '/private/evidence', 'operation_id': op})
    assert apply(Context(db, actor='cli'), command).replayed
    ingest(db, report(number='101'))
    assert match_references(db, {'model': 'XY-100'})['candidate_count'] == 2
