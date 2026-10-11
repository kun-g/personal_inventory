"""Normalize, dedupe and render order rows copied from screenshot frames."""
import re
import unicodedata
from decimal import Decimal, InvalidOperation

# Title/spec prefixes shorter than this are not treated as a clipped copy of a longer row.
MIN_PREFIX = 4


def clean(value):
    text = unicodedata.normalize('NFKC', '' if value is None else str(value))
    return re.sub(r'\s+', ' ', text).strip()


def key_text(value):
    return re.sub(r'\s+', '', clean(value)).casefold()


def norm_amount(value):
    text = clean(value).replace(',', '').replace('¥', '').replace('￥', '')
    match = re.search(r'\d+(?:\.\d+)?', text)
    if not match:
        return ''
    try:
        amount = Decimal(match.group(0))
    except InvalidOperation:
        return ''
    return f'{amount.quantize(Decimal("0.01"))}'


def norm_time(value):
    text = clean(value).replace('年', '-').replace('月', '-').replace('日', '')
    text = text.replace('/', '-').replace('.', '-')
    match = re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})', text)
    if not match:
        return ''
    year, month, day = (int(part) for part in match.groups())
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return ''
    return f'{year:04d}-{month:02d}-{day:02d}'


def norm_qty(value):
    if value is None or value == '':
        return None
    match = re.search(r'\d+', clean(value))
    if not match:
        return None
    qty = int(match.group(0))
    return qty if qty > 0 else None


def _titles_compatible(left, right):
    """Specs must match exactly. An empty spec does not absorb a different spec."""
    if key_text(left.get('sku')) != key_text(right.get('sku')):
        return False
    a, b = key_text(left['title']), key_text(right['title'])
    if a == b:
        return True
    longer, shorter = (a, b) if len(a) >= len(b) else (b, a)
    short_row = left if len(a) <= len(b) else right
    if len(shorter) < MIN_PREFIX or not longer.startswith(shorter):
        return False
    # A priced row is its own order. Only a clipped title with the same spec folds in.
    return not short_row.get('amount')


def _same_text(left, right):
    return key_text(left) == key_text(right)


def same_order(left, right):
    if not key_text(left.get('title')) or not key_text(right.get('title')):
        return False
    for field in ('platform', 'shop', 'status'):
        if not _same_text(left.get(field), right.get(field)):
            return False
    if not _titles_compatible(left, right):
        return False
    if left.get('amount') and right.get('amount') and left['amount'] != right['amount']:
        return False
    if left.get('quantity') and right.get('quantity') and left['quantity'] != right['quantity']:
        return False
    if left.get('ordered_at') and right.get('ordered_at') and not _same_text(left.get('ordered_at'), right.get('ordered_at')):
        return False
    return True


def _prefer(current, incoming, field):
    old, new = current.get(field) or '', incoming.get(field) or ''
    if not old:
        return new
    if not new:
        return old
    return new if len(key_text(new)) > len(key_text(old)) else old


def _merge(current, incoming):
    for field in ('platform', 'shop', 'title', 'sku', 'status'):
        current[field] = _prefer(current, incoming, field)
    if not current['amount']:
        current['amount'] = incoming['amount']
    if not current['ordered_at']:
        current['ordered_at'] = incoming['ordered_at']
    if current['quantity'] is None:
        current['quantity'] = incoming['quantity']
    current['frames'] = sorted(set(current['frames']) | set(incoming['frames']))


def row_from_model(raw, frame):
    if not isinstance(raw, dict):
        return None
    title = clean(raw.get('title'))
    if not title:
        return None
    return {
        'platform': clean(raw.get('platform')),
        'shop': clean(raw.get('shop')),
        'title': title,
        'sku': clean(raw.get('sku')),
        'quantity': norm_qty(raw.get('quantity')),
        'amount': norm_amount(raw.get('amount')),
        'ordered_at': clean(raw.get('ordered_at')),
        'status': clean(raw.get('status')),
        'frames': [int(frame)],
    }


def _soft_field_mismatch(left, right):
    """True when the only identity difference is a blank platform, shop, spec or status."""
    soft = False
    for field in ('platform', 'shop', 'sku', 'status'):
        a, b = key_text(left.get(field)), key_text(right.get(field))
        if a and b and a != b:
            return False
        if bool(a) != bool(b):
            soft = True
    if not soft or key_text(left.get('title')) != key_text(right.get('title')):
        return False
    if left.get('amount') and right.get('amount') and left['amount'] != right['amount']:
        return False
    if left.get('quantity') and right.get('quantity') and left['quantity'] != right['quantity']:
        return False
    if left.get('ordered_at') and right.get('ordered_at') and not _same_text(left.get('ordered_at'), right.get('ordered_at')):
        return False
    if set(left.get('frames') or []) & set(right.get('frames') or []):
        return False
    return True


def _mark_possible_duplicates(orders):
    for order in orders:
        order['possible_duplicate'] = False
    for i, left in enumerate(orders):
        for right in orders[i + 1:]:
            if _soft_field_mismatch(left, right):
                left['possible_duplicate'] = True
                right['possible_duplicate'] = True


def dedupe(frame_rows):
    """Merge a card only with the same card on another frame.

    Two rows from the same frame are two purchases. A later frame with one matching
    row updates only one of them, so two copies plus one later sighting stay two orders.
    """
    merged = []
    for row in frame_rows:
        frame = int(row['frames'][0])
        incoming = {**row, 'frames': list(row['frames'])}
        found = next((item for item in merged if frame not in item['frames'] and same_order(item, incoming)), None)
        if found is None:
            merged.append(incoming)
        else:
            _merge(found, incoming)
    _mark_possible_duplicates(merged)
    return merged


def identity(order):
    """Comparable purchase identity, independent of which frame it was read from."""
    return (
        key_text(order.get('platform')),
        key_text(order.get('shop')),
        key_text(order.get('title')),
        key_text(order.get('sku')),
        norm_qty(order.get('quantity')),
        norm_amount(order.get('amount')),
        norm_time(order.get('ordered_at')),
        key_text(order.get('status')),
    )


def render_markdown(orders, frames_sent):
    lines = ['# 订单清单', '', f'共 {len(orders)} 条。送帧 {frames_sent}。', '',
             '| # | 平台 | 店铺 | 商品 | 规格 | 数量 | 实付 | 时间 | 状态 | 帧 | 备注 |',
             '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for n, order in enumerate(orders, 1):
        cells = [order['platform'], order['shop'], order['title'], order['sku'],
                 '' if order['quantity'] is None else str(order['quantity']),
                 order['amount'], order['ordered_at'], order['status'],
                 '、'.join(str(frame) for frame in order['frames']),
                 '可能重复' if order.get('possible_duplicate') else '']
        lines.append('| ' + ' | '.join(cell.replace('|', '/') for cell in [str(n), *cells]) + ' |')
    lines.append('')
    return '\n'.join(lines)
