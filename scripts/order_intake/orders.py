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


def _present_agree(left, right):
    """Empty fills from the other row; two different values do not merge."""
    return not left or not right or left == right


def _titles_compatible(left, right):
    a, b = key_text(left['title']), key_text(right['title'])
    if a == b:
        return _present_agree(key_text(left['sku']), key_text(right['sku']))
    longer, shorter = (a, b) if len(a) >= len(b) else (b, a)
    short_row = left if len(a) <= len(b) else right
    long_row = right if short_row is left else left
    if len(shorter) < MIN_PREFIX or not longer.startswith(shorter):
        return False
    # A complete row (price and spec both present) is its own order, not a clipped prefix.
    if short_row['amount'] and key_text(short_row['sku']):
        return False
    return _present_agree(key_text(short_row['sku']), key_text(long_row['sku']))


def same_order(left, right):
    if not key_text(left.get('title')) or not key_text(right.get('title')):
        return False
    for field in ('platform', 'shop'):
        if not _present_agree(key_text(left.get(field)), key_text(right.get(field))):
            return False
    if not _titles_compatible(left, right):
        return False
    if left.get('amount') and right.get('amount') and left['amount'] != right['amount']:
        return False
    if left.get('quantity') and right.get('quantity') and left['quantity'] != right['quantity']:
        return False
    left_time, right_time = norm_time(left.get('ordered_at')), norm_time(right.get('ordered_at'))
    if left_time and right_time and left_time != right_time:
        return False
    if not _present_agree(key_text(left.get('status')), key_text(right.get('status'))):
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
    ordered = norm_time(raw.get('ordered_at')) or clean(raw.get('ordered_at'))
    return {
        'platform': clean(raw.get('platform')),
        'shop': clean(raw.get('shop')),
        'title': title,
        'sku': clean(raw.get('sku')),
        'quantity': norm_qty(raw.get('quantity')),
        'amount': norm_amount(raw.get('amount')),
        'ordered_at': ordered,
        'status': clean(raw.get('status')),
        'frames': [int(frame)],
    }


def dedupe(frame_rows):
    """Collapse the same order seen on several frames. frame_rows already carry frame numbers."""
    merged = []
    for row in frame_rows:
        found = next((item for item in merged if same_order(item, row)), None)
        if found is None:
            merged.append({**row, 'frames': list(row['frames'])})
        else:
            _merge(found, row)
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
             '| # | 平台 | 店铺 | 商品 | 规格 | 数量 | 实付 | 时间 | 状态 | 帧 |',
             '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for n, order in enumerate(orders, 1):
        cells = [order['platform'], order['shop'], order['title'], order['sku'],
                 '' if order['quantity'] is None else str(order['quantity']),
                 order['amount'], order['ordered_at'], order['status'],
                 '、'.join(str(frame) for frame in order['frames'])]
        lines.append('| ' + ' | '.join(cell.replace('|', '/') for cell in [str(n), *cells]) + ' |')
    lines.append('')
    return '\n'.join(lines)
