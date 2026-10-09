"""Read-only consumable restock and expiry computation.

Consumables carry a small machine-readable convention in the free-text ``notes``
field, the same place F4 stores capability tags, so no schema change is needed::

    补货：少于 1 卷
    有效期：2026-12-31
    防潮

This module owns that convention. The HTTP endpoint and the MCP tool both read
the computed list, so the threshold, expiry and dampness rules live in one place
instead of being re-parsed in every agent prompt.
"""
import re
from datetime import date

from flask import abort, jsonify, request

DAMP = '防潮'
THRESHOLD = re.compile(r'补货\s*[:：]\s*(?P<op>少于|低于|不足|不超过|不多于|<=|≤|<)\s*'
                       r'(?P<quantity>\d+(?:\.\d+)?)\s*(?P<unit>\S+)')
EXPIRY = re.compile(r'(?:有效期|保质期至)\s*[:：]\s*(?P<date>\d{4}-\d{2}-\d{2})')
OPERATORS = {'少于': '<', '低于': '<', '不足': '<', '<': '<',
             '<=': '<=', '≤': '<=', '不超过': '<=', '不多于': '<='}
SEVERITY = ['expired', 'expiring', 'low', 'unverified', 'unit_mismatch', 'no_threshold']
NEEDS = {'expired': '已过期', 'expiring': '临期', 'low': '补货', 'unverified': '确认余量',
         'unit_mismatch': '核对单位', 'no_threshold': '设置阈值'}


def _segments(notes):
    return [part.strip() for part in re.split(r'[\n；;]', notes or '') if part.strip()]


def _number(value):
    return int(value) if float(value).is_integer() else round(float(value), 3)


def _parse(notes):
    threshold = None
    for part in _segments(notes):
        match = THRESHOLD.search(part)
        if match:
            threshold = {'raw': part, 'operator': OPERATORS[match['op']],
                         'quantity': _number(match['quantity']), 'unit': match['unit']}
            break
    expires_on = None
    for part in _segments(notes):
        match = EXPIRY.search(part)
        if match:
            try:
                date.fromisoformat(match['date'])
            except ValueError:
                continue
            expires_on = match['date']
            break
    return threshold, expires_on, DAMP in (notes or '')


def _reason(status, item, threshold, expires_on, days_left):
    if 'expired' in status:
        return f'有效期 {expires_on} 已过期 {-days_left} 天'
    if 'expiring' in status:
        return f'有效期 {expires_on}，还有 {days_left} 天'
    if 'unit_mismatch' in status:
        return f"阈值单位 {threshold['unit']} 与库存单位 {item['unit']} 不一致"
    if 'low' in status:
        prefix = '估计' if item['precision'] == 'estimate' else ''
        return (f"{prefix}余量 {_number(item['quantity'])} {item['unit']}，"
                f"低于阈值 {threshold['quantity']} {threshold['unit']}")
    if 'unverified' in status:
        return '设有补货阈值，但余量未知，需先估计'
    if 'no_threshold' in status:
        return '耗材尚未设置补货阈值'
    return '余量达标'


def _profile(item, horizon, today):
    category = item['category'] or ''
    notes = item['notes'] or ''
    threshold, expires_on, damp = _parse(notes)
    tracked = '耗材' in category or threshold is not None or expires_on is not None or damp
    if not tracked:
        return None
    days_left = (date.fromisoformat(expires_on) - today).days if expires_on else None
    status = []
    if days_left is not None:
        if days_left < 0:
            status.append('expired')
        elif days_left <= horizon:
            status.append('expiring')
    quantity, precision = item['quantity'], item['precision']
    if threshold:
        if quantity is not None and precision != 'unknown' and threshold['unit'] != item['unit']:
            status.append('unit_mismatch')
        elif quantity is None or precision == 'unknown':
            status.append('unverified')
        else:
            below = (quantity < threshold['quantity'] if threshold['operator'] == '<'
                     else quantity <= threshold['quantity'])
            if below:
                status.append('low')
    elif expires_on is None and '耗材' in category:
        status.append('no_threshold')
    if not status:
        status = ['ok']
    needs = [NEEDS[code] for code in status if code in NEEDS]
    if damp:
        needs.append('防潮检查')
    attention = damp or any(code != 'ok' for code in status)
    return {'id': item['id'], 'name': item['name'], 'category': category,
            'location_id': item['location_id'], 'quantity': quantity,
            'precision': precision, 'unit': item['unit'], 'threshold': threshold,
            'expires_on': expires_on, 'days_left': days_left, 'damp_sensitive': damp,
            'status': status, 'needs': needs,
            'reason': _reason(status, item, threshold, expires_on, days_left),
            'attention': attention}


def _rank(status):
    return min((SEVERITY.index(code) for code in status if code in SEVERITY), default=len(SEVERITY))


def install(app, now):
    @app.get('/api/consumables')
    def consumables():
        raw_days = request.args.get('days', '30')
        try:
            horizon = int(raw_days)
        except (TypeError, ValueError):
            horizon = 0
        if not 1 <= horizon <= 365:
            abort(400, 'days 必须是 1–365 的整数')
        mode = request.args.get('filter', 'attention')
        if mode not in ('attention', 'all'):
            abort(400, 'filter 只能是 attention 或 all')
        category = request.args.get('category', '').strip()
        today = date.today()
        locations = {row['id']: row['name'] for row in app.db().execute('SELECT id,name FROM locations')}
        tracked = []
        for row in app.db().execute('SELECT * FROM items'):
            item = dict(row)
            if category and category.casefold() not in (item['category'] or '').casefold():
                continue
            data = _profile(item, horizon, today)
            if data is None:
                continue
            data['location'] = locations.get(item['location_id'], '')
            tracked.append(data)
        tracked.sort(key=lambda d: (not d['attention'], _rank(d['status']), (d['name'] or '').casefold()))
        attention = [d for d in tracked if d['attention']]
        summary = {'total': len(tracked), 'attention': len(attention),
                   'low': sum('low' in d['status'] for d in tracked),
                   'expiring': sum('expiring' in d['status'] for d in tracked),
                   'expired': sum('expired' in d['status'] for d in tracked),
                   'unverified': sum('unverified' in d['status'] for d in tracked),
                   'no_threshold': sum('no_threshold' in d['status'] for d in tracked)}
        items = tracked if mode == 'all' else attention
        return jsonify(generated_at=now(), horizon_days=horizon, items=items, summary=summary)
