import json

import pytest

from scripts.order_intake.payment_details import parse_payment_details
from scripts.order_intake.purchase_report import jd_observations


def line(text, x, y):
    return {'text': text, 'box': [x, y, 160, 28]}


def sheet(rows, cash='0', footer=True):
    lines = [line('background price ¥999', 50, 280), line('金额明细', 280, 385)]
    for n, (label, amount) in enumerate(rows):
        lines += [line(label, 50, 450 + n * 58), line(amount, 530, 450 + n * 58)]
    if footer:
        lines += [line(f'共减¥999 合计¥{cash}', 400, 1298), line('确定', 300, 1380)]
    return {'width': 692, 'height': 1524, 'lines': lines}


def test_e_card_payment_is_added_back_while_promotion_stays_a_discount():
    p = parse_payment_details(sheet([('商品总价', '¥120'), ('运费', '¥0'),
                                    ('促销立减', '-¥20'), ('礼品卡和领货码', '-¥100')]), 'a.jpg')
    assert p['status'] == 'reconciled'
    assert p['discount_total'] == '20.00'
    assert p['stored_value_payment'] == p['order_payment_total'] == '100.00'
    assert p['cash_remainder'] == '0.00'


def test_partial_card_and_cash_payment_are_not_counted_twice():
    p = parse_payment_details(sheet([('商品总价', '¥120'), ('优惠券', '-¥20'),
                                    ('京东E卡', '-¥60')], cash='40'), 'a.jpg')
    assert p['status'] == 'reconciled'
    assert p['order_payment_total'] == '100.00'


def test_shipping_waiver_and_membership_discount_are_separate_from_card():
    p = parse_payment_details(sheet([('商品总价', '¥40'), ('运费', '¥6'), ('PLUS专享95折', '-¥2'),
                                    ('PLUS免运费', '-¥6'), ('礼金', '-¥3'),
                                    ('礼品卡和领货码', '-¥35')]), 'a.jpg')
    assert p['status'] == 'reconciled'
    assert p['discount_total'] == '11.00'
    assert p['fees'] == '6.00'
    assert p['order_payment_total'] == '35.00'


@pytest.mark.parametrize('rows', [
    [('商品总价', '¥120'), ('促销立减', '-¥200'), ('礼品卡和领货码', '-¥100')],
    [('商品总价', '¥120'), ('不认识的抵扣', '-¥20'), ('礼品卡和领货码', '-¥100')],
    [('商品总价', '¥120'), ('促销立减', '-¥20'), ('优惠明细子项', '-¥20'), ('礼品卡和领货码', '-¥100')],
])
def test_ocr_error_unknown_deduction_or_expanded_child_row_prevents_a_paid_total(rows):
    p = parse_payment_details(sheet(rows), 'a.jpg')
    assert p['status'] == 'needs_review'
    assert p['order_payment_total'] is None


def test_partial_sheet_does_not_claim_complete_payment():
    p = parse_payment_details(sheet([('商品总价', '¥120')], footer=False), 'a.jpg')
    assert p['status'] == 'incomplete'


def test_pending_order_never_claims_paid_even_if_amounts_reconcile(tmp_path):
    (tmp_path / 'details.json').write_text(json.dumps({'orders': [
        {'fields': {'number': '10001'}, 'detailImages': ['detail.jpg'], 'paymentImages': ['payment.jpg']}]}))
    (tmp_path / 'detail.ocr.json').write_text(json.dumps({'width': 692, 'height': 1524, 'lines': []}))
    (tmp_path / 'payment.ocr.json').write_text(json.dumps(sheet([('商品总价', '¥120')], cash='120')))
    p = jd_observations(tmp_path)[0]['payment']
    assert p['status'] == 'payment_not_confirmed'
    assert p['order_payment_total'] is None
    assert p['calculated_amount_due'] == '120.00'
