"""Item purchase facts. Unknown amounts stay null and are never displayed as zero."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation

from inventory.errors import DomainError
from .normalize import text

FIELD_KEYS = ('platform', 'shop', 'order_number', 'purchased_at', 'line_label', 'sku', 'currency')
AMOUNT_KEYS = ('order_amount', 'line_amount', 'discount', 'actual_payment')
AMOUNT_LABELS = {
    'order_amount': '订单金额', 'line_amount': '商品条目金额',
    'discount': '优惠', 'actual_payment': '实际支付',
}
ORDER_SCOPE = '订单口径'
LINE_SCOPE = '本条目'
GIFT_COST_REASON = '赠品，单件成本未分摊'
MULTI_LINE_REASON = '同单多商品，条目金额未分摊'
MULTI_QUANTITY_REASON = '购买数量大于 1，未按件分摊，避免重复计价'
SHARED_LINK_REASON = '同一订单条目已关联其他物品，未按件分摊，避免重复计价'
UNKNOWN_AMOUNT_REASON = '金额未知'
UNRECONCILED_REASON = '支付尚未核对，金额未知'
ORDER_PAGE_LABELS = ('订单金额', '商品总价')
ACTUAL_PAGE_LABEL = '实付款'
RECONCILED_STATUS = 'reconciled'
COMPOSITION_STATUSES = (RECONCILED_STATUS, 'payment_not_confirmed')
ORDER_SOURCE = 'order'
MANUAL_SOURCE = 'manual'
AGENT_SOURCE = 'agent'
AGENT_ACTORS = ('mcp', 'worker')
E_CARD_LABEL = 'E卡'
CASH_LABEL = '现金'
ARCHIVED_SOURCE = '来源条目已归档'
SPLIT_ORIGIN = '由份额拆分产生，购买金额留在原物品，未复制到本份额'
STATUS_LABELS = {
    'candidate': '候选', 'confirmed': '已确认', 'rejected': '已否定', 'unlinked': '已解绑',
}
USER_CONFIRM_LABEL = '已确认（用户）'
AGENT_CONFIRM_LABEL = '代理确认'
LINK_STATUSES = tuple(STATUS_LABELS)


def fact_source(actor):
    """MCP and worker writes are agent facts. Only a person's edit is manual."""
    return AGENT_SOURCE if actor in AGENT_ACTORS else MANUAL_SOURCE


def status_label(status, actor=None):
    if status == 'confirmed':
        return AGENT_CONFIRM_LABEL if actor in AGENT_ACTORS else USER_CONFIRM_LABEL
    return STATUS_LABELS[status]


def parse_money(value):
    """Blank is unknown. An explicit zero stays zero and is not treated as unknown."""
    if value is None or value == '':
        return None
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, (str, int)):
        raise DomainError('invalid', '金额需为十进制文本或整数；未知请留空，不要用 0 表示未知')
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise DomainError('invalid', '金额不是有效数字') from None
    if not number.is_finite() or number < 0 or number > Decimal('1000000000'):
        raise DomainError('invalid', '金额超出有效范围')
    return format(number.quantize(Decimal('0.01')), 'f')


def slot(value, source, unknown_reason=None):
    return {'value': value, 'source': source, 'unknown_reason': unknown_reason}


def empty_document():
    document = {key: slot(None, MANUAL_SOURCE) for key in FIELD_KEYS}
    document['amounts'] = {key: slot(None, MANUAL_SOURCE) for key in AMOUNT_KEYS}
    document['amounts']['payments'] = []
    document['payments_source'] = MANUAL_SOURCE
    document['cost_note'] = None
    document['cost_note_source'] = MANUAL_SOURCE
    return document


def _present(value):
    if value is None or value == '':
        return None
    return str(value)


def _multi_quantity(ordered):
    return type(ordered) is int and ordered > 1


def _known_payment(payment, key):
    if payment.get(key) in (None, ''):
        return None
    return _present(payment.get(key))


def _selected_amounts(order):
    """Unreconciled payment totals stay unknown. A page label decides where page_total may go."""
    payment = order.get('payment') or {}
    money = order.get('money') or {}
    status = payment.get('status')
    label = money.get('page_total_label')
    page_total = _present(money.get('page_total'))
    amounts_ok = status == RECONCILED_STATUS
    if amounts_ok:
        goods = _known_payment(payment, 'goods_total')
        if goods is None and label in ORDER_PAGE_LABELS:
            goods = page_total
        discount = _known_payment(payment, 'discount_total')
        if discount is None:
            discount = _present(money.get('page_reduction'))
        actual = _known_payment(payment, 'order_payment_total')
        if actual is None and label == ACTUAL_PAGE_LABEL:
            actual = page_total
        gap = UNKNOWN_AMOUNT_REASON
    else:
        goods = page_total if label in ORDER_PAGE_LABELS else None
        discount = None
        actual = None
        gap = UNRECONCILED_REASON
    payments = []
    if status in COMPOSITION_STATUSES:
        for method, label, key in (('e_card', E_CARD_LABEL, 'stored_value_payment'),
                                   ('cash', CASH_LABEL, 'cash_remainder')):
            if payment.get(key) not in (None, ''):
                payments.append({'method': method, 'label': label, 'value': _present(payment[key]),
                                 'source': ORDER_SOURCE})
    return goods, discount, actual, payments, gap, amounts_ok


def project_document(order, line, *, line_count, ordered_quantity, other_confirmed):
    """Order-level amounts stay order-scoped. Item cost stays unknown when it cannot be allocated."""
    money = order.get('money') or {}
    gift = str((line.get('acquisition') or {}).get('kind') or '').startswith('gift')
    goods, discount, actual, payments, gap, amounts_ok = _selected_amounts(order)
    priced = goods if amounts_ok else None
    if other_confirmed:
        shared = SHARED_LINK_REASON
    elif _multi_quantity(ordered_quantity):
        shared = MULTI_QUANTITY_REASON
    elif line_count > 1:
        shared = MULTI_LINE_REASON
    else:
        shared = None
    if gift:
        line_amount, line_reason = None, line.get('cost_basis') or GIFT_COST_REASON
        actual_value, actual_reason = None, line_reason
    elif line.get('allocated_cost'):
        line_amount, line_reason = line['allocated_cost'], None
        actual_value = None if shared else actual
        actual_reason = shared if shared else (None if actual is not None else gap)
    elif shared:
        line_amount, line_reason = None, shared
        actual_value, actual_reason = None, shared
    else:
        line_amount = priced
        line_reason = None if priced is not None else gap
        actual_value = actual
        actual_reason = None if actual is not None else gap
    document = empty_document()
    values = {
        'platform': order.get('platform'), 'shop': order.get('shop'),
        'order_number': order.get('order_number'),
        'purchased_at': order.get('paid_at') or order.get('ordered_at'),
        'line_label': line.get('name'), 'sku': line.get('sku'),
        'currency': money.get('currency') or None,
    }
    for key, value in values.items():
        document[key] = slot(value, ORDER_SOURCE)
    document['amounts']['order_amount'] = slot(goods, ORDER_SOURCE, None if goods is not None else gap)
    document['amounts']['line_amount'] = slot(line_amount, ORDER_SOURCE, line_reason)
    document['amounts']['discount'] = slot(discount, ORDER_SOURCE, None if discount is not None else gap)
    document['amounts']['actual_payment'] = slot(actual_value, ORDER_SOURCE, actual_reason)
    document['amounts']['payments'] = payments
    document['payments_source'] = ORDER_SOURCE
    document['cost_note'] = line_reason
    document['cost_note_source'] = ORDER_SOURCE
    return document


def keep_manual(current, projected):
    """A later capture may refresh order-sourced fields. Manual edits stay."""
    if not current:
        return projected
    result = deepcopy(projected)
    for key in FIELD_KEYS:
        if (current.get(key) or {}).get('source') == MANUAL_SOURCE:
            result[key] = deepcopy(current[key])
    for key in AMOUNT_KEYS:
        existing = (current.get('amounts') or {}).get(key) or {}
        if existing.get('source') == MANUAL_SOURCE:
            result['amounts'][key] = deepcopy(existing)
    if current.get('payments_source') == MANUAL_SOURCE:
        result['amounts']['payments'] = deepcopy((current.get('amounts') or {}).get('payments') or [])
        result['payments_source'] = MANUAL_SOURCE
    if current.get('cost_note_source') == MANUAL_SOURCE:
        result['cost_note'] = current.get('cost_note')
        result['cost_note_source'] = MANUAL_SOURCE
    return result


def _payments(value, source):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 12:
        raise DomainError('invalid', '支付构成必须是有限列表')
    rows = []
    for row in value:
        if not isinstance(row, dict):
            raise DomainError('invalid', '支付构成的每一项必须是对象')
        method = text(row.get('method'), required=True, limit=40)
        label = text(row.get('label'), required=True, limit=40)
        rows.append({'method': method, 'label': label, 'value': parse_money(row.get('value')), 'source': source})
    return rows


def apply_changes(document, changes, *, source=MANUAL_SOURCE):
    if not isinstance(changes, dict) or not changes:
        raise DomainError('invalid', '请填写要补录或修改的购买信息')
    allowed = set(FIELD_KEYS) | set(AMOUNT_KEYS) | {'payments', 'cost_note'}
    if set(changes) - allowed:
        raise DomainError('invalid', '购买信息包含不支持的字段')
    result = deepcopy(document or empty_document())
    for key in FIELD_KEYS:
        if key not in changes:
            continue
        value = changes[key]
        result[key] = slot(None if value is None else text(value, limit=300), source)
    for key in AMOUNT_KEYS:
        if key not in changes:
            continue
        parsed = parse_money(changes[key])
        result['amounts'][key] = slot(parsed, source, None if parsed is not None else UNKNOWN_AMOUNT_REASON)
    if 'payments' in changes:
        result['amounts']['payments'] = _payments(changes['payments'], source)
        result['payments_source'] = source
    if 'cost_note' in changes:
        note = changes['cost_note']
        result['cost_note'] = None if note is None else text(note, limit=500)
        result['cost_note_source'] = source
    return result


def present_amount(key, slot_value, currency):
    known = slot_value.get('value') is not None
    scope = ORDER_SCOPE if key in ('order_amount', 'discount') else LINE_SCOPE
    return {
        'key': key, 'label': AMOUNT_LABELS[key], 'scope': scope, 'currency': currency,
        'text': slot_value['value'] if known else '未知', 'known': known,
        'value': slot_value.get('value'), 'source': slot_value.get('source'),
        'unknown_reason': None if known else slot_value.get('unknown_reason'),
    }


def present_document(document):
    currency = (document.get('currency') or {}).get('value')
    amounts = document.get('amounts') or {}
    payments = []
    for row in amounts.get('payments') or []:
        known = row.get('value') is not None
        payments.append({**row, 'text': row['value'] if known else '未知', 'known': known,
                         'scope': ORDER_SCOPE, 'currency': currency,
                         'unknown_reason': None if known else UNKNOWN_AMOUNT_REASON})
    return {
        'fields': {key: document.get(key) for key in FIELD_KEYS},
        'amounts': {key: present_amount(key, amounts[key], currency) for key in AMOUNT_KEYS if key in amounts},
        'payments': payments,
        'cost_note': document.get('cost_note'),
        'currency': currency,
    }
