"""Read the JD amount-detail sheet, keeping stored-value payment out of discounts."""
from decimal import Decimal
import re

from .purchases import money


def parse_payment_details(ocr, filename):
    lines = ocr['lines']
    heading = next((l for l in lines if re.sub(r'\s+', '', l['text']) == '金额明细'), None)
    if not heading:
        return None
    body = [l for l in lines if l['box'][1] > heading['box'][1] + heading['box'][3]]
    footer = next((l for l in reversed(body) if re.search(r'合计\s*[¥￥Y]', l['text'])), None)
    if not footer or not any(l['text'].strip() == '确定' for l in body):
        return {'status': 'incomplete', 'evidence_file': filename, 'rows': []}
    cash = re.search(r'合计\s*[¥￥Y]\s*([\d,]+(?:\.\d+)?)', footer['text'])
    if not cash:
        return {'status': 'incomplete', 'evidence_file': filename, 'rows': []}
    cash_amount = money(cash[1].replace(',', ''))
    kinds = {
        '商品总价': 'goods', '运费': 'fee', '税费': 'fee', '服务费': 'fee',
        '促销立减': 'discount', '优惠券': 'discount', '京豆': 'discount',
        '红包': 'discount', '支付立减': 'discount', '优惠': 'discount',
        'PLUS专享95折': 'discount', 'PLUS免运费': 'discount', '礼金': 'discount',
        '礼品卡和领货码': 'stored_value', '京东E卡': 'stored_value',
        'E卡': 'stored_value', '京东卡': 'stored_value', '礼品卡': 'stored_value',
        '余额': 'stored_value', '京东余额': 'stored_value',
    }
    rows, consumed = [], set()
    for line in sorted(body, key=lambda l: (l['box'][1], l['box'][0])):
        if id(line) in consumed or line['box'][1] >= footer['box'][1] - 20:
            continue
        row_lines = sorted([l for l in body if abs(l['box'][1] - line['box'][1]) < 16], key=lambda l: l['box'][0])
        consumed.update(map(id, row_lines))
        raw = ' '.join(l['text'] for l in row_lines)
        match = re.search(r'([-−–]?\s*[¥￥Y]\s*([\d,]+(?:\.\d+)?))', raw)
        if not match:
            continue
        label = re.sub(r'\s+', '', raw[:match.start()]).rstrip('：:')
        # Do not silently count a subtotal, unknown coupon, or expanded child row.
        kind = kinds.get(label, 'unknown')
        rows.append({'label': label, 'amount': money(match[2].replace(',', '')),
                     'kind': kind, 'raw': raw})
    goods = [r for r in rows if r['kind'] == 'goods']
    total = lambda kind: sum((Decimal(r['amount']) for r in rows if r['kind'] == kind), Decimal(0))
    gross = total('goods') + total('fee')
    discount = total('discount')
    stored = total('stored_value')
    balanced = len(goods) == 1 and not any(r['kind'] == 'unknown' for r in rows)
    balanced = balanced and gross - discount - stored == Decimal(cash_amount)
    return {'status': 'reconciled' if balanced else 'needs_review', 'evidence_file': filename,
            'rows': rows, 'goods_total': money(total('goods')) if len(goods) == 1 else None,
            'fees': money(total('fee')), 'discount_total': money(discount),
            'stored_value_payment': money(stored), 'cash_remainder': cash_amount,
            'order_payment_total': money(Decimal(cash_amount) + stored) if balanced else None,
            'cash_method': '银行卡' if any('使用银行卡支付' in l['text'] for l in body) else None,
            'formula': '现金支付 + 礼品卡等储值支付 = 商品总价 + 费用 - 优惠'}
