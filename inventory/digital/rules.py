"""Field rules for digital holdings: fixed choices, money, dates, phone numbers and dates ahead.

One validator serves HTTP, MCP reads and inbox import. Choices accept the code or
its Chinese label and always store the code. Amounts stay in their own currency.
"""
import calendar
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import functools
import json
from pathlib import Path
import re

from inventory.errors import DomainError
from inventory.values import identifier

KINDS = {'subscription': '订阅', 'domain': '域名', 'server': '服务器', 'phone': '号码', 'other': '其他'}
GROUPS = {'ai': 'AI', 'design': '设计', 'dev_cloud': '开发与云', 'tools_storage': '工具与存储',
          'media_reading': '影音阅读', 'other': '其他'}
CYCLES = {'monthly': '月', 'quarterly': '季', 'yearly': '年', 'multi_year': 'N 年', 'usage': '按量',
          'one_time': '一次性'}
STATUSES = {'active': '在扣', 'cancelled': '已取消', 'failed': '扣款失败', 'stopped': '已停',
            'arrears': '欠费', 'suspended': '停机', 'reclaimed': '已回收'}
PHONE_STATUSES = frozenset(('arrears', 'suspended', 'reclaimed'))
IMPACTS = {'rejoin': '随时可重订', 'data_loss': '会丢数据', 'taken_back': '会被收走', 'irreplaceable': '断了买不回'}
USERS = {'personal': '个人', 'company': '公司'}
PAYERS = {'personal': '个人', 'company': '公司', 'unknown': '未知'}
PAYMENTS = {'auto': '自动扣费', 'manual': '手动充值'}
DEFAULT_IMPACT = {'subscription': 'rejoin', 'domain': 'taken_back', 'server': 'data_loss',
                  'phone': 'taken_back', 'other': 'rejoin'}
CYCLE_MONTHS = {'monthly': 1, 'quarterly': 3, 'yearly': 12}
FIELDS = ('name', 'kind', 'group', 'amount', 'currency', 'cycle', 'cycle_years', 'quantity',
          'last_charged_on', 'next_charge_on', 'channel', 'used_by', 'paid_by', 'status', 'ends_on',
          'impact', 'notes', 'evidence', 'item_id', 'phone')
PHONE_FIELDS = ('number', 'carrier', 'purpose', 'payment', 'last_topup_on', 'bound_accounts')
DEFAULTS = {'kind': 'subscription', 'group': 'other', 'amount': None, 'currency': 'CNY', 'cycle_years': None,
            'quantity': 1, 'last_charged_on': None, 'next_charge_on': None, 'channel': '', 'used_by': 'personal',
            'paid_by': 'unknown', 'status': 'active', 'ends_on': None, 'impact': None, 'notes': '',
            'evidence': [], 'item_id': None, 'phone': None}
CONFIG_PATH = Path(__file__).with_name('config.json')


def invalid(message, field):
    return DomainError('invalid', message, details={'field': field})


def choice(value, table, field):
    if isinstance(value, str):
        value = value.strip()
        if value in table:
            return value
        for code, label in table.items():
            if value == label:
                return code
    raise invalid(f'{field} 只能是：' + '、'.join(f'{code}（{label}）' for code, label in table.items()), field)


def text(value, field, limit, *, required=False):
    if value is None:
        value = ''
    if not isinstance(value, str) or len(value) > limit:
        raise invalid(f'{field} 需要不超过 {limit} 字的文本', field)
    value = value.strip()
    if required and not value:
        raise invalid(f'请填写 {field}', field)
    return value


def money(value, field='amount', *, required=False):
    """Decimal text in the original currency; ranges and prose are rejected, never parsed."""
    if value is None or value == '':
        if required:
            raise invalid('请填写金额', field)
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise invalid('金额必须是数字', field)
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise invalid('金额必须是一个数字，不能写范围、币种或说明', field) from None
    if not number.is_finite() or number < 0 or number > Decimal('1000000000') or number.as_tuple().exponent < -4:
        raise invalid('金额需要 0 到 10 亿之间、最多 4 位小数', field)
    if number == number.quantize(Decimal('0.01')):
        return format(number.quantize(Decimal('0.01')), 'f')
    return format(number.normalize(), 'f')


def currency(value, field='currency'):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z]{3}', value.strip()):
        raise invalid('币种用三位字母代码，例如 CNY、USD、HKD', field)
    return value.strip().upper()


def day(value, field):
    if value is None or value == '':
        return None
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value.strip()):
        raise invalid(f'{field} 需要 YYYY-MM-DD 日期', field)
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise invalid(f'{field} 不是有效日期', field) from None


def positive_int(value, field, *, minimum=1, maximum=10000):
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())
        else:
            raise invalid(f'{field} 需要整数', field)
    if not minimum <= value <= maximum:
        raise invalid(f'{field} 需要 {minimum} 到 {maximum} 之间的整数', field)
    return value


def phone_number(value, field='phone.number'):
    """International format. Mainland 11-digit numbers gain +86; no carrier prefix list is assumed.

    None or blank means the line is recorded before its number is known.
    """
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if not isinstance(value, str):
        raise invalid('号码需要文本，例如 +86 开头的国际格式', field)
    raw = re.sub(r'[\s\-().]', '', value)
    if raw.startswith('00'):
        raw = '+' + raw[2:]
    if not raw.startswith('+'):
        if not re.fullmatch(r'1\d{10}', raw):
            raise invalid('号码用国际格式，例如 +86 或 +852 开头', field)
        raw = '+86' + raw
    if not re.fullmatch(r'\+[1-9]\d{6,14}', raw):
        raise invalid('号码格式不正确：+ 后面是 7 到 15 位数字', field)
    return raw


def item_id(value):
    if value in (None, ''):
        return None
    try:
        return identifier(value)
    except DomainError:
        raise invalid('item_id 需要实物的记录编号', 'item_id') from None


def masked_number(number):
    """Only the last four digits stay visible, following the serial masking precedent."""
    return '•' * (len(number) - 4) + number[-4:] if len(number) > 4 else number


def evidence(value):
    """Source file plus mail date and sender. Mail bodies and subjects are not stored."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 20:
        raise invalid('evidence 需要最多 20 条的列表', 'evidence')
    result = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) - {'file', 'email_date', 'sender'}:
            raise invalid('evidence 每条只能有 file、email_date、sender；不保存邮件原文', 'evidence')
        row = {'file': text(entry.get('file'), 'evidence.file', 300),
               'email_date': day(entry.get('email_date'), 'evidence.email_date'),
               'sender': text(entry.get('sender'), 'evidence.sender', 200)}
        if not row['file'] and not row['sender']:
            raise invalid('evidence 每条至少写来源文件或发件人', 'evidence')
        result.append(row)
    return result


def channel(value):
    value = text(value, 'channel', 60)
    if re.search(r'\d{7,}', re.sub(r'[\s\-]', '', value)):
        raise invalid('扣费渠道只写卡尾号，不要写完整卡号', 'channel')
    return value


def phone(value, current=None):
    if not isinstance(value, dict) or set(value) - set(PHONE_FIELDS):
        raise invalid('phone 只能包含：' + '、'.join(PHONE_FIELDS), 'phone')
    merged = {**(current or {}), **value}
    accounts = merged.get('bound_accounts') or []
    if not isinstance(accounts, list) or len(accounts) > 50:
        raise invalid('bound_accounts 需要最多 50 条的列表', 'phone.bound_accounts')
    return {'number': phone_number(merged.get('number')),
            'carrier': text(merged.get('carrier'), 'phone.carrier', 40),
            'purpose': text(merged.get('purpose'), 'phone.purpose', 120),
            'payment': choice(merged.get('payment', 'auto'), PAYMENTS, 'phone.payment'),
            'last_topup_on': day(merged.get('last_topup_on'), 'phone.last_topup_on'),
            'bound_accounts': [text(a, 'phone.bound_accounts', 60, required=True) for a in accounts]}


def record(data):
    """Validate a complete holding (defaults or the current row already merged)."""
    unknown = set(data) - set(FIELDS)
    if unknown:
        raise invalid('不支持的字段：' + '、'.join(sorted(unknown)), sorted(unknown)[0])
    data = {**DEFAULTS, **data}
    kind = choice(data['kind'], KINDS, 'kind')
    result = {
        'name': text(data.get('name'), 'name', 120, required=True),
        'kind': kind,
        'group': choice(data['group'], GROUPS, 'group'),
        'amount': money(data['amount']),
        'currency': currency(data['currency']),
        'cycle': choice(data.get('cycle'), CYCLES, 'cycle'),
        'cycle_years': None,
        'quantity': positive_int(data['quantity'], 'quantity'),
        'last_charged_on': day(data['last_charged_on'], 'last_charged_on'),
        'next_charge_on': day(data['next_charge_on'], 'next_charge_on'),
        'channel': channel(data['channel']),
        'used_by': choice(data['used_by'], USERS, 'used_by'),
        'paid_by': choice(data['paid_by'], PAYERS, 'paid_by'),
        'status': choice(data['status'], STATUSES, 'status'),
        'ends_on': day(data['ends_on'], 'ends_on'),
        'impact': choice(data['impact'] or DEFAULT_IMPACT[kind], IMPACTS, 'impact'),
        'notes': text(data['notes'], 'notes', 2000),
        'evidence': evidence(data['evidence']),
        'item_id': item_id(data['item_id']),
        'phone': None,
    }
    if result['cycle'] == 'multi_year':
        result['cycle_years'] = positive_int(data['cycle_years'], 'cycle_years', minimum=2, maximum=20)
    elif data['cycle_years'] not in (None, ''):
        raise invalid('只有 multi_year（N 年）需要 cycle_years', 'cycle_years')
    if kind == 'phone':
        result['phone'] = phone(data['phone'] if data['phone'] is not None else {})
    elif data['phone'] is not None:
        raise invalid('只有号码条目可以填 phone', 'phone')
    if result['status'] in PHONE_STATUSES and kind != 'phone':
        raise invalid('欠费、停机、已回收只用于号码', 'status')
    if result['status'] == 'cancelled' and not result['ends_on']:
        raise invalid('已取消要写明用到哪天（ends_on）', 'ends_on')
    return result


def labels(holding):
    return {'kind': KINDS[holding['kind']], 'group': GROUPS[holding['group']], 'cycle': CYCLES[holding['cycle']],
            'status': STATUSES[holding['status']], 'impact': IMPACTS[holding['impact']],
            'used_by': USERS[holding['used_by']], 'paid_by': PAYERS[holding['paid_by']]}


def reimbursable(holding):
    """Company uses it, the person pays: listed separately as awaiting reimbursement."""
    return holding['used_by'] == 'company' and holding['paid_by'] == 'personal'


def add_months(start, months):
    index = start.month - 1 + months
    year, month = start.year + index // 12, index % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def cycle_months(holding):
    if holding['cycle'] == 'multi_year':
        return 12 * holding['cycle_years']
    return CYCLE_MONTHS.get(holding['cycle'])


def _month_gap(start, end):
    return (end.year - start.year) * 12 + end.month - start.month


@functools.cache
def _committed_tolerance(path):
    value = json.loads(path.read_text(encoding='utf-8')).get('anchor_tolerance_days')
    return positive_int(value, 'anchor_tolerance_days', minimum=0, maximum=7)


def anchor_tolerance():
    """Days a charge may land before or after its cycle date and still be that cycle's charge.

    Only the committed config sets it: stored anchors depend on it, so every
    write and read uses the same value.
    """
    return _committed_tolerance(CONFIG_PATH)


def cycle_step(anchor, day, months, tolerance):
    """k when day is within tolerance days of anchor + k cycles (month ends truncated), else None."""
    base = _month_gap(anchor, day) // months
    distance, step = min((abs((add_months(anchor, k * months) - day).days), k) for k in (base - 1, base, base + 1))
    return step if distance <= tolerance else None


def _first_anchor(dates, months):
    """A new holding's anchor: the date that most of its other dates fall exactly on.

    Exactly means anchor + k cycles with month ends truncated, so 3-31 explains
    2-28 but 2-28 does not explain 3-31. On a tie, matches on the same day (not
    by truncation) count first, so 2-28 and 3-28 beat a late 4-30; then the
    larger day, then the later date. A first charge a few days off cannot
    become the anchor.
    """
    days = sorted({date.fromisoformat(day) for day in dates})

    def rank(candidate):
        hits = [other for other in days if other != candidate and cycle_step(candidate, other, months, 0) is not None]
        return len(hits), sum(other.day == candidate.day for other in hits), candidate.day, candidate

    return max(days, key=rank)


def cycle_anchor(holding, previous=None, charges=()):
    """The stored date that fixes the billing day; every expected date is anchor + k cycles.

    A new holding picks its anchor from all its saved dates and charges (see
    _first_anchor). From then on only the latest date decides: the later saved
    date (last or next charge) or a newer charge. Within the tolerance of anchor +
    k cycles keeps the anchor, month ends included, so an off-cycle charge earlier
    in a batch or a charge a few days late does not move it; further off means the
    billing day changed and the latest date replaces it. Charges backfilled before
    the anchor are ignored.
    """
    months = cycle_months(holding)
    saved = [day for day in (holding['last_charged_on'], holding['next_charge_on']) if day]
    if previous:
        dates = saved + [day for day in charges if day >= previous]
        anchor = date.fromisoformat(previous)
    else:
        dates = saved + list(charges)
        anchor = _first_anchor(dates, months) if dates and months else None
    if not dates:
        return previous
    latest = date.fromisoformat(max(dates))
    if months is None or cycle_step(anchor, latest, months, anchor_tolerance()) is None:
        anchor = latest
    return anchor.isoformat()


def _anchor(holding):
    anchor = holding.get('cycle_anchor_on') or holding['next_charge_on'] or holding['last_charged_on']
    return date.fromisoformat(anchor) if anchor else None


def next_charge(holding, today):
    """(date or None, inferred). Only active holdings with a fixed cycle are inferred.

    A stored date today or later wins. Otherwise the first anchor + k cycles that
    is not before today and not already paid by the last charge, computed from the
    anchor every time so month ends do not drift. A charge up to the tolerance
    early pays the cycle date just after it.
    """
    stored = date.fromisoformat(holding['next_charge_on']) if holding['next_charge_on'] else None
    months = cycle_months(holding)
    if holding['status'] != 'active' or months is None or (stored and stored >= today):
        return stored, False
    anchor = _anchor(holding)
    if anchor is None:
        return None, False
    last = holding['last_charged_on']
    paid = last and date.fromisoformat(last) + timedelta(days=anchor_tolerance())
    step = _month_gap(anchor, today) // months - 1
    while (due := add_months(anchor, step * months)) < today or (paid and due <= paid):
        step += 1
    return due, True


def charges_between(holding, start, end):
    """Every expected charge date in [start, end], with whether each one is inferred.

    A saved date within the tolerance of a cycle date stands for that cycle; the
    dates after it still come from the anchor.
    """
    first, inferred = next_charge(holding, start)
    if first is None or first < start or first > end:
        return []
    found = [(first, inferred)]
    months = cycle_months(holding)
    if holding['status'] != 'active' or months is None:
        return found
    anchor = _anchor(holding)
    step = cycle_step(anchor, first, months, anchor_tolerance()) if anchor else None
    base, step = (first, 1) if step is None else (anchor, step + 1)
    while (following := add_months(base, step * months)) <= end:
        found.append((following, True))
        step += 1
    return found


def monthly_amount(holding):
    """(Decimal per month in the original currency, or None, reason)."""
    if holding['amount'] is None:
        return None, '金额未知'
    if holding['cycle'] == 'one_time':
        return None, '一次性，不计入每月'
    amount = Decimal(holding['amount'])
    if holding['cycle'] == 'usage':
        return amount, None  # Usage-based amounts are recorded as a typical month.
    return amount / cycle_months(holding), None


def load_config(data_dir=None):
    """Committed fixed rates, optionally overridden by <data>/digital-config.json."""
    config = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
    override = Path(data_dir) / 'digital-config.json' if data_dir else None
    if override is not None and override.is_file():
        local = json.loads(override.read_text(encoding='utf-8'))
        if not isinstance(local, dict):
            raise DomainError('invalid', 'digital-config.json 需要 JSON 对象')
        if 'anchor_tolerance_days' in local:
            raise DomainError('invalid', 'anchor_tolerance_days 决定存下的锚定日，只能在 inventory/digital/config.json 修改')
        rates = {**config['rates'], **(local.get('rates') or {})}
        config = {**config, **local, 'rates': rates}
    try:
        rates = {currency(code, 'rates'): Decimal(str(rate)) for code, rate in config['rates'].items()}
    except (InvalidOperation, DomainError):
        raise DomainError('invalid', '汇率配置需要三位币种代码和数字') from None
    if any(not rate.is_finite() or rate <= 0 for rate in rates.values()):
        raise DomainError('invalid', '汇率必须大于 0')
    return {'base_currency': currency(config['base_currency'], 'base_currency'), 'rates': rates,
            'phone_topup_days': positive_int(config['phone_topup_days'], 'phone_topup_days', maximum=3650),
            'window_days': positive_int(config['window_days'], 'window_days', maximum=366)}


def to_base(amount, code, config):
    rate = config['rates'].get(code)
    return None if rate is None else amount * rate


def cents(value):
    return None if value is None else format(value.quantize(Decimal('0.01')), 'f')
