"""Read-only views: holdings, the monthly summary, charges ahead, risks and similar holdings.

Phone numbers are masked in every view unless the caller explicitly reveals a
list or detail. Summaries and reminders never reveal them.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
import re

from inventory.items.service import item_brief
from . import store
from .rules import (FIELDS, GROUPS, KINDS, PAYERS, STATUSES, USERS, cents, charges_between, choice, cycle_months,
                    labels, masked_number, monthly_amount, next_charge, reimbursable, to_base)

APPROXIMATE = '粗算：按配置里的固定汇率折合，不联网取汇率；年付和多年付按月平摊；只算状态为在扣的条目。'
CRITICAL = ('taken_back', 'irreplaceable')
HELD = ('active', 'failed', 'arrears', 'suspended')
RISK_TYPES = {
    'lapse_soon': '会被收走或买不回，30 天内要续',
    'cancelled_ending': '已取消，快到截止日',
    'charge_failed': '扣款失败',
    'phone_status': '号码欠费或停机',
    'phone_topup': '手动充值的号码太久没充',
    'phone_rebind': '号码已回收，需要换绑',
    'phone_number_missing': '号码待补',
}


def today():
    return date.today()


def phone_view(phone, *, reveal=False):
    """A line whose number is not filled in yet has number and number_tail None and nothing to mask."""
    if phone is None:
        return None
    number = phone['number']
    if number is None:
        return {**phone, 'number_masked': False, 'number_tail': None}
    return {**phone, 'number': number if reveal else masked_number(number),
            'number_masked': not reveal, 'number_tail': number[-4:]}


def view(holding, as_of, *, reveal=False):
    """next_charge_on is only ever the saved value; an inferred date has its own fields."""
    upcoming, inferred = next_charge(holding, as_of)
    monthly, note = monthly_amount(holding)
    result = {key: holding[key] for key in FIELDS if key != 'phone'}
    result.update(
        id=holding['id'], next_charge_inferred_on=upcoming.isoformat() if inferred else None,
        next_charge_is_inferred=inferred, cycle_anchor_on=holding['cycle_anchor_on'],
        labels=labels(holding), reimbursable=reimbursable(holding),
        monthly_amount=cents(monthly), monthly_note=note, phone=phone_view(holding['phone'], reveal=reveal),
        import_source=({'source': holding['source'], 'source_id': holding['source_id']}
                       if holding['source'] is not None else None),
        version=holding['version'], created_at=holding['created_at'], updated_at=holding['updated_at'])
    return result


def list_holdings(conn, *, as_of, kind='', group='', status='', reveal=False):
    filters = [(key, choice(value, table, key) if value.strip() else '')
               for key, value, table in (('kind', kind, KINDS), ('group', group, GROUPS), ('status', status, STATUSES))]
    holdings = store.all_holdings(conn)
    return [view(h, as_of, reveal=reveal) for h in holdings
            if all(not value or h[key] == value for key, value in filters)]


def get_holding(conn, holding_id, *, as_of, reveal=False):
    holding = store.require(conn, holding_id)
    charges = store.charges(conn, holding_id)
    months = defaultdict(lambda: {'count': 0, 'totals': defaultdict(Decimal)})
    for charge in charges:
        month = months[charge['charged_on'][:7]]
        month['count'] += 1
        month['totals'][charge['currency']] += Decimal(charge['amount'])
    return dict(view(holding, as_of, reveal=reveal),
                item=item_brief(conn, holding['item_id']) if holding['item_id'] else None,
                charges=charges,
                monthly_charges=[{'month': key, 'count': value['count'],
                                  'totals': {code: cents(total) for code, total in sorted(value['totals'].items())}}
                                 for key, value in sorted(months.items(), reverse=True)])


def _row(holding, monthly=None, base=None):
    return {'id': holding['id'], 'name': holding['name'], 'kind': holding['kind'], 'group': holding['group'],
            'status': holding['status'], 'used_by': holding['used_by'], 'paid_by': holding['paid_by'],
            'amount': holding['amount'], 'currency': holding['currency'], 'cycle': holding['cycle'],
            'cycle_years': holding['cycle_years'], 'quantity': holding['quantity'],
            'monthly_amount': cents(monthly), 'monthly_base': cents(base)}


def _money(values):
    return {code: cents(value) for code, value in values.items()}


def _rates(config):
    return {code: format(rate.normalize(), 'f') for code, rate in sorted(config['rates'].items())}


def summary(conn, config, *, as_of):
    """Monthly equivalents in the base currency. Totals count active holdings only."""
    zero = Decimal(0)
    total = reimbursable_total = zero
    by_user = {code: zero for code in USERS}
    by_payer = {code: zero for code in PAYERS}
    by_group = {code: zero for code in GROUPS}
    by_status = {code: zero for code in STATUSES}
    rows, reimbursements, unpriced = [], [], []
    holdings = store.all_holdings(conn)
    for holding in holdings:
        monthly, note = monthly_amount(holding)
        base = to_base(monthly, holding['currency'], config) if monthly is not None else None
        if monthly is not None and base is None:
            note = f"没有 {holding['currency']} 的汇率"
        if base is None:
            if holding['status'] == 'active':
                unpriced.append(dict(_row(holding, monthly), reason=note))
            continue
        by_status[holding['status']] += base
        if holding['status'] != 'active':
            continue
        total += base
        by_user[holding['used_by']] += base
        by_payer[holding['paid_by']] += base
        by_group[holding['group']] += base
        rows.append(_row(holding, monthly, base))
        if reimbursable(holding):
            reimbursable_total += base
            reimbursements.append(rows[-1])
    rows.sort(key=lambda row: (-Decimal(row['monthly_base']), row['name']))
    reimbursements.sort(key=lambda row: (-Decimal(row['monthly_base']), row['name']))
    return {
        'as_of': as_of.isoformat(), 'base_currency': config['base_currency'], 'approximate': True,
        'note': APPROXIMATE, 'rates': _rates(config), 'counted_status': 'active',
        'monthly_total': cents(total), 'ai_subtotal': cents(by_group['ai']),
        'by_used_by': _money(by_user), 'by_paid_by': _money(by_payer), 'by_group': _money(by_group),
        'by_status': _money(by_status),
        'reimbursable': {'monthly_total': cents(reimbursable_total), 'holdings': reimbursements},
        'holdings': rows, 'unpriced': unpriced,
        'counts': {'holdings': len(holdings), 'active': sum(h['status'] == 'active' for h in holdings)},
    }


def _charge_day_unknown(holding, as_of):
    """Active with a fixed cycle but no saved date to infer from, so it can never show up ahead.

    Usage and one-time holdings have no fixed charge day. Manual top-up phones have none either:
    risks remind when a top-up is overdue or was never recorded.
    """
    phone = holding['phone']
    return (holding['status'] == 'active' and cycle_months(holding) is not None
            and not (phone and phone['payment'] == 'manual') and next_charge(holding, as_of)[0] is None)


def upcoming(conn, config, *, as_of, days):
    """Expected charges in [as_of, as_of + days], including inferred dates; never a past date.

    undated lists the active holdings left out because their charge day is unknown, largest first.
    """
    until = as_of + timedelta(days=days)
    charges, totals, base_total, unpriced = [], defaultdict(Decimal), Decimal(0), 0
    undated, undated_total = [], Decimal(0)
    for holding in store.all_holdings(conn):
        if holding['status'] != 'active':
            continue
        if _charge_day_unknown(holding, as_of):
            monthly, _ = monthly_amount(holding)
            base = to_base(monthly, holding['currency'], config) if monthly is not None else None
            undated_total += base or 0
            undated.append(_row(holding, monthly, base))
            continue
        for when, inferred in charges_between(holding, as_of, until):
            amount = Decimal(holding['amount']) if holding['amount'] is not None else None
            base = to_base(amount, holding['currency'], config) if amount is not None else None
            if amount is not None:
                totals[holding['currency']] += amount
            if base is None:
                unpriced += 1
            else:
                base_total += base
            charges.append({'date': when.isoformat(), 'inferred': inferred, 'holding': _row(holding),
                            'amount': holding['amount'], 'currency': holding['currency'],
                            'base_amount': cents(base), 'channel': holding['channel']})
    charges.sort(key=lambda row: (row['date'], row['holding']['name']))
    undated.sort(key=lambda row: (row['monthly_base'] is None, -Decimal(row['monthly_base'] or 0), row['name']))
    return {'as_of': as_of.isoformat(), 'days': days, 'until': until.isoformat(),
            'base_currency': config['base_currency'], 'approximate': True, 'note': APPROXIMATE,
            'charges': charges, 'totals': {code: cents(total) for code, total in sorted(totals.items())},
            'base_total': cents(base_total), 'unpriced': unpriced,
            'undated': undated, 'undated_monthly_total': cents(undated_total)}


def _risk(kind, holding, as_of, reason, when=None, **extra):
    return {'type': kind, 'label': RISK_TYPES[kind], 'reason': reason,
            'date': when.isoformat() if when else None,
            'days_left': (when - as_of).days if when else None, 'holding': view(holding, as_of), **extra}


def risks(conn, config, *, as_of, days, topup_days):
    """Things that cause trouble when they lapse. Monthly renewals only count through an expiry date."""
    until = as_of + timedelta(days=days)
    found = []
    for holding in store.all_holdings(conn):
        status, ends = holding['status'], holding['ends_on'] and date.fromisoformat(holding['ends_on'])
        if holding['impact'] in CRITICAL and status in HELD:
            due, _ = next_charge(holding, as_of)
            impact = labels(holding)['impact']
            if ends and ends <= until:
                state = f'已过期 {(as_of - ends).days} 天' if ends < as_of else f'{ends.isoformat()} 到期'
                found.append(_risk('lapse_soon', holding, as_of, f'{impact}，{state}', ends))
            elif (due and as_of <= due <= until and holding['cycle'] not in ('monthly', 'usage')):
                found.append(_risk('lapse_soon', holding, as_of, f'{impact}，{due.isoformat()} 要续费', due))
        if status == 'cancelled' and ends and as_of <= ends <= until:
            found.append(_risk('cancelled_ending', holding, as_of,
                               f'已取消，用到 {ends.isoformat()}；确认真的不要了', ends))
        if status == 'failed':
            found.append(_risk('charge_failed', holding, as_of, '扣款失败；换卡以后可能恢复扣费'))
        phone = holding['phone']
        if phone is None:
            continue
        if status in ('arrears', 'suspended'):
            found.append(_risk('phone_status', holding, as_of, f'号码{STATUSES[status]}'))
        elif status == 'active' and phone['payment'] == 'manual':
            last = phone['last_topup_on'] and date.fromisoformat(phone['last_topup_on'])
            if last is None:
                found.append(_risk('phone_topup', holding, as_of, '手动充值，没有记录最近一次充值日'))
            elif (as_of - last).days > topup_days:
                found.append(_risk('phone_topup', holding, as_of,
                                   f'手动充值，距最近一次充值 {(as_of - last).days} 天（超过 {topup_days} 天）', last))
        if status == 'reclaimed' and phone['bound_accounts']:
            # Rebound accounts are removed from the list; an empty list means the rebinding is done.
            accounts = phone['bound_accounts']
            found.append(_risk('phone_rebind', holding, as_of,
                               f'号码已被回收，{len(accounts)} 个绑定账号需要逐个换绑', bound_accounts=accounts))
        if phone['number'] is None and status in HELD:
            found.append(_risk('phone_number_missing', holding, as_of, '还没填号码，在详情里补上'))
    order = list(RISK_TYPES)
    found.sort(key=lambda row: (order.index(row['type']), row['date'] or '9999', row['holding']['name']))
    counts = {kind: sum(row['type'] == kind for row in found) for kind in RISK_TYPES}
    return {'as_of': as_of.isoformat(), 'days': days, 'topup_days': topup_days, 'items': found, 'counts': counts}


def name_key(value):
    return re.sub(r'[\W_]+', '', value.casefold())


def name_reason(left, right):
    """'同名' or '名称相近' when one normalised name contains the other; None otherwise."""
    left, right = name_key(left), name_key(right)
    if not left or not right:
        return None
    if left == right:
        return '同名'
    if min(len(left), len(right)) >= 2 and (left in right or right in left):
        return '名称相近'
    return None


def similar(conn, *, as_of, name='', group='', keyword=''):
    """「想订 X，是不是已经有同类了」: name, group and keyword matches, cancelled ones included."""
    group = choice(group, GROUPS, 'group') if group.strip() else ''
    keyword = keyword.strip().casefold()
    matches = []
    for holding in store.all_holdings(conn):
        reasons, score = [], 0
        by_name = name_reason(name, holding['name']) if name.strip() else None
        if by_name:
            reasons.append(by_name)
            score += 3 if by_name == '同名' else 2
        if keyword and any(keyword in value.casefold() for value in
                           (holding['name'], holding['notes'], GROUPS[holding['group']])):
            reasons.append('关键词')
            score += 1
        if group and holding['group'] == group:
            reasons.append('同分组')
            score += 1
        if score:
            matches.append({'holding': view(holding, as_of), 'reasons': reasons, 'score': score})
    matches.sort(key=lambda row: (-row['score'], row['holding']['status'] != 'active', row['holding']['name']))
    return {'query': {'name': name, 'group': group, 'keyword': keyword}, 'has_similar': bool(matches),
            'matches': matches}
