"""Idle review from import-time signals.

The item API strips `original`, which holds the Obsidian purchase date, price
and usage frequency. This module is the only place that reads those fields.
It never returns the note body, so serial numbers and gift recipients stay out
of the report. Confirmed decisions still go through the existing item update.
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

AGED_DAYS = 3 * 365
SCOPE_PREFIXES = (
    '衣物',
    '数码设备',
    '电脑与配件',
    '书籍与资料/书籍',
    '配饰',
    '箱包',
)
DUPLICATE_CATEGORIES = (
    '数码设备/手机与平板',
    '数码设备/音频',
    '数码设备/可穿戴',
    '电脑与配件/电脑',
)
DISPOSITIONS = ('送人', '卖掉', '丢弃', '处理')
LOW_USE_REASONS = (
    ('电子工具与耗材', 'consumable'),
    ('日用与家居/洗护', 'consumable'),
    ('厨房与餐具', 'consumable'),
    ('家电', 'appliance'),
    ('玩具与收藏', 'collectible'),
)
FREQUENCIES = {'高': 'high', '中': 'medium', '低': 'low'}
PRICE = re.compile(r'^\d+(?:\.\d+)?$')
KEEP = re.compile(r'^复盘：(\d{4}-\d{2}-\d{2}) 继续留着$')
REUSE = re.compile(r'^复用：(.{1,40})$')
DISPOSITION = re.compile(r'^处置：(送人|卖掉|丢弃|处理)$')
_MONEY = Decimal('0.01')


def decision_changes(notes, condition, *, decision, today, project=''):
    """Return the `update_item` changes for one confirmed review decision.

    `keep` and `reuse` do not change condition. The four dispositions set
    `condition` to `disposed` and record which one in a single notes line.
    """
    decision = str(decision or '').strip()
    if decision == 'keep':
        if condition == 'disposed':
            raise ValueError('已处理的物品不能标成继续留着')
        line = f'复盘：{today.isoformat()} 继续留着'
        return {'notes': _replace(notes, KEEP, line)}
    if decision == 'reuse':
        if condition == 'disposed':
            raise ValueError('已处理的物品不能放进项目')
        name = str(project or '').strip()
        if not name or len(name) > 40 or any(char in name for char in '\n\r'):
            raise ValueError('请用不超过 40 字的项目名')
        return {'notes': _replace(notes, REUSE, f'复用：{name}')}
    if decision in DISPOSITIONS:
        return {
            'notes': _replace(notes, DISPOSITION, f'处置：{decision}'),
            'condition': 'disposed',
        }
    raise ValueError('未知的复盘决定')


def build_report(rows, *, today):
    """Summarise idle candidates, duplicate holdings, past disposals and spend."""
    excluded = {'disposed': 0, 'incoming': 0, 'out_of_scope': 0, 'kept': 0, 'in_scope_not_idle': 0}
    coverage = {
        'items': 0,
        'with_frequency': 0,
        'with_purchase_date': 0,
        'with_price': 0,
        'missing_price': 0,
        'unparsed_price': 0,
        'unrecognized_frequency': 0,
    }
    idle = []
    out_of_scope_low = []
    disposed = []
    duplicates = {category: [] for category in DUPLICATE_CATEGORIES}
    kept = []
    reuse = []
    marked_disposition = []
    warnings = []
    spend_year = {}
    spend_category = {}

    for row in rows:
        coverage['items'] += 1
        signals = _signals(row)
        _count_coverage(coverage, signals)
        _add_spend(spend_year, spend_category, signals)
        marks = _marks(row)
        if marks['kept']:
            kept.append({'id': signals['id'], 'name': signals['name'], 'on': marks['kept']})
        if marks['reuse']:
            reuse.append({'id': signals['id'], 'name': signals['name'], 'project': marks['reuse']})
        if marks['disposition']:
            marked_disposition.append({
                'id': signals['id'], 'name': signals['name'], 'action': marks['disposition'],
            })
        active = signals['condition'] not in ('disposed', 'incoming')
        if marks['disposition'] and signals['condition'] != 'disposed':
            warnings.append({
                'id': signals['id'], 'name': signals['name'], 'code': 'disposition_without_disposed',
            })
        published = _public(signals, today)
        if signals['condition'] == 'disposed':
            excluded['disposed'] += 1
            disposed.append(published)
            continue
        if signals['condition'] == 'incoming':
            excluded['incoming'] += 1
            continue
        if _duplicate_category(signals['category']):
            duplicates[signals['category']].append(published)
        if not _in_scope(signals['category']):
            excluded['out_of_scope'] += 1
            if signals['frequency'] == 'low':
                out_of_scope_low.append({**published, 'why': _low_use_why(signals['category'])})
            continue
        if marks['kept']:
            excluded['kept'] += 1
            continue
        reason = _idle_reason(signals, today)
        if reason:
            idle.append({**published, 'reason': reason})
        else:
            excluded['in_scope_not_idle'] += 1

    idle.sort(key=lambda item: (item['age_days'] is None, -(item['age_days'] or 0), item['name']))
    disposed.sort(key=lambda item: item['name'])
    out_of_scope_low.sort(key=lambda item: item['name'])
    return {
        'as_of': today.isoformat(),
        'rules': {
            'usage_frequency': 'import',
            'purchase_date': 'import',
            'purchase_price': 'import',
            'last_modified': 'ignored',
            'last_found': 'not_recorded',
            'aged_days': AGED_DAYS,
            'scope': list(SCOPE_PREFIXES),
            'duplicate_categories': list(DUPLICATE_CATEGORIES),
            'dispositions': list(DISPOSITIONS),
            'keep_suppresses_idle': True,
        },
        'coverage': coverage,
        'excluded': excluded,
        'idle': idle,
        'out_of_scope_low': out_of_scope_low,
        'duplicates': [
            {'category': category, 'items': items}
            for category, items in duplicates.items() if len(items) >= 2
        ],
        'disposed': disposed,
        'reviewed': {'kept': kept, 'reuse': reuse, 'disposition': marked_disposition},
        'warnings': warnings,
        'spend': _spend(spend_year, spend_category, coverage),
    }


def _signals(row):
    front = _front_matter(_cell(row, 'original'))
    frequency_raw = _field(front, '使用频率')
    if not frequency_raw:
        frequency, frequency_known, frequency_unrecognized = 'unknown', False, False
    elif frequency_raw in FREQUENCIES:
        frequency, frequency_known, frequency_unrecognized = FREQUENCIES[frequency_raw], True, False
    else:
        frequency, frequency_known, frequency_unrecognized = 'unknown', False, True
    price_raw = _field(front, '购买价格')
    if not price_raw:
        price, price_state = None, 'missing'
    else:
        price = _price(price_raw)
        price_state = 'priced' if price is not None else 'unparsed'
    purchased = _date(_field(front, '购买日期'))
    return {
        'id': _cell(row, 'id'),
        'name': _cell(row, 'name'),
        'category': _cell(row, 'category'),
        'condition': _cell(row, 'condition') or 'untested',
        'frequency': frequency,
        'frequency_known': frequency_known,
        'frequency_unrecognized': frequency_unrecognized,
        'purchased_on': purchased,
        'price': price,
        'price_state': price_state,
    }


def _public(signals, today):
    purchased = signals['purchased_on']
    return {
        'id': signals['id'],
        'name': signals['name'],
        'category': signals['category'],
        'frequency': signals['frequency'],
        'purchased_on': None if purchased is None else purchased.isoformat(),
        'age_days': None if purchased is None else (today - purchased).days,
        'price': None if signals['price'] is None else f'{signals["price"]:.2f}',
    }


def _idle_reason(signals, today):
    if signals['frequency'] == 'low':
        return 'low_frequency'
    purchased = signals['purchased_on']
    if signals['frequency'] == 'unknown' and purchased is not None and (today - purchased).days >= AGED_DAYS:
        return 'aged_unknown'
    return None


def _count_coverage(coverage, signals):
    if signals['frequency_known']:
        coverage['with_frequency'] += 1
    if signals['frequency_unrecognized']:
        coverage['unrecognized_frequency'] += 1
    if signals['purchased_on'] is not None:
        coverage['with_purchase_date'] += 1
    if signals['price_state'] == 'priced':
        coverage['with_price'] += 1
    elif signals['price_state'] == 'unparsed':
        coverage['unparsed_price'] += 1
    else:
        coverage['missing_price'] += 1


def _add_spend(by_year, by_category, signals):
    year = '未知' if signals['purchased_on'] is None else str(signals['purchased_on'].year)
    category = signals['category'].split('/', 1)[0] or '未分类'
    for bucket, key in ((by_year, year), (by_category, category)):
        entry = bucket.setdefault(key, {'total': Decimal('0.00'), 'priced_count': 0, 'missing_price': 0, 'unparsed_price': 0})
        if signals['price_state'] == 'priced':
            entry['total'] += signals['price']
            entry['priced_count'] += 1
        elif signals['price_state'] == 'unparsed':
            entry['unparsed_price'] += 1
        else:
            entry['missing_price'] += 1


def _spend(by_year, by_category, coverage):
    def rows(bucket, key_name, reverse_total):
        items = []
        for key, entry in bucket.items():
            items.append({
                key_name: key,
                'total': f'{entry["total"]:.2f}',
                'priced_count': entry['priced_count'],
                'missing_price': entry['missing_price'],
                'unparsed_price': entry['unparsed_price'],
            })
        if reverse_total:
            items.sort(key=lambda item: (-Decimal(item['total']), item[key_name]))
        else:
            items.sort(key=lambda item: (item[key_name] == '未知', item[key_name]))
        return items

    total = sum((entry['total'] for entry in by_year.values()), Decimal('0.00'))
    return {
        'currency': 'CNY',
        'total': f'{total:.2f}',
        'priced_count': coverage['with_price'],
        'missing_price': coverage['missing_price'],
        'unparsed_price': coverage['unparsed_price'],
        'by_year': rows(by_year, 'year', False),
        'by_category': rows(by_category, 'category', True),
    }


def _marks(row):
    found = {'kept': None, 'reuse': None, 'disposition': None}
    for line in _cell(row, 'notes').split('\n'):
        text = line.strip()
        keep = KEEP.fullmatch(text)
        if keep and _date(keep.group(1)):
            found['kept'] = keep.group(1)
        reuse = REUSE.fullmatch(text)
        if reuse and reuse.group(1).strip() == reuse.group(1):
            found['reuse'] = reuse.group(1)
        disposition = DISPOSITION.fullmatch(text)
        if disposition:
            found['disposition'] = disposition.group(1)
    return found


def _front_matter(original):
    if not original.startswith('---\n'):
        return ''
    parts = original.split('---', 2)
    return parts[1] if len(parts) >= 3 else ''


def _field(front, key):
    prefix = key + ':'
    for line in front.splitlines():
        if line.startswith(prefix):
            return line.split(':', 1)[1].strip().strip('"').strip("'")
    return None


def _date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _price(value):
    if not PRICE.fullmatch(value):
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return amount.quantize(_MONEY, rounding=ROUND_HALF_UP)


def _cell(row, key):
    try:
        value = row[key]
    except (KeyError, IndexError):
        return ''
    return '' if value is None else str(value)


def _in_scope(category):
    return any(category == prefix or category.startswith(prefix + '/') for prefix in SCOPE_PREFIXES)


def _duplicate_category(category):
    return category in DUPLICATE_CATEGORIES


def _low_use_why(category):
    for prefix, why in LOW_USE_REASONS:
        if category == prefix or category.startswith(prefix + '/'):
            return why
    return 'other'


def _replace(notes, pattern, line):
    kept = [row for row in str(notes or '').split('\n') if not pattern.fullmatch(row.strip())]
    while kept and kept[-1] == '':
        kept.pop()
    kept.append(line)
    return '\n'.join(kept)
