"""Consumable actions and read projection over the existing attribute documents.

Remaining amounts are independent of stock counts/project balances. No ledger or
second profile is stored: attribute_history supplies the dated observations.
"""
import copy
import json
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from attributes import CONSUMABLE_CATEGORY, consumable_traits
from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.errors import DomainError
from inventory.items.attributes import _item, _stored, replace_document
from inventory.quantities import quantity_value

ACTIONS = ('record_remaining', 'restock', 'replace_desiccant')
DEFAULT_RATES = (
    (('焊锡',), ('卷',), 60),
    (('pla', '打印'), ('卷',), 50),
    (('树脂',), ('瓶',), 60),
    (('胶',), ('支', '件'), 120),
    (('热缩',), ('卷',), 180),
    (('电池',), ('节', '粒'), 90),
)
NEEDS = {'expired': '已过期', 'expiring': '临期', 'low': '补货',
         'unverified': '确认余量', 'unit_mismatch': '核对单位',
         'no_threshold': '设置阈值', 'desiccant_due': '更换干燥剂'}


class ConsumableAction(Command):
    uuid_target = True
    kind = 'consumables.action'
    fields = frozenset(('action', 'version', 'reason', 'quantity', 'precision', 'unit'))

    def _execute(self, ctx):
        action = self.payload.get('action')
        if action not in ACTIONS:
            raise DomainError('invalid', '耗材动作无效')
        item = _item(ctx.conn, self.target)
        if item['category'] != CONSUMABLE_CATEGORY:
            raise DomainError('invalid', '该物品不属于耗材分类')
        if item['condition'] in ('disposed', 'incoming'):
            raise DomainError('invalid', '已处理或待发货物品不能记录耗材动作')
        current, version = _stored(ctx.conn, self.target)
        operations._expect_version(version, self.payload.get('version'),
                                   '属性已被修改，请重新查看', strict=True, entity='attributes')
        traits = consumable_traits(current)
        document = copy.deepcopy(current)
        parameters = document['parameters']

        def fact(value):
            # Agent observations must not impersonate a user-confirmed fact.
            return {'value': str(value), 'source': 'record' if ctx.actor == 'mcp' else 'user',
                    'confidence': 'inferred' if ctx.actor == 'mcp' else 'confirmed',
                    'evidence': self.payload.get('reason', '')}

        if action == 'replace_desiccant':
            if not traits['damp_sensitive']:
                raise DomainError('invalid', '请先在耗材属性中标记需要防潮')
            parameters['desiccant_replaced_on'] = fact(date.today().isoformat())
        else:
            precision = self.payload.get('precision')
            unit = self.payload.get('unit')
            if precision not in ('exact', 'estimate', 'unknown'):
                raise DomainError('invalid', '余量精度无效')
            if not isinstance(unit, str) or not 1 <= len(unit.strip()) <= 20:
                raise DomainError('invalid', '请填写余量单位（最多 20 字）')
            unit = unit.strip()
            if precision == 'unknown':
                if action == 'restock' or self.payload.get('quantity') is not None:
                    raise DomainError('invalid', '补货后需填写已知余量；未知余量不能带数值')
                quantity = None
            else:
                try:
                    quantity = quantity_value(self.payload.get('quantity'))
                except ValueError:
                    raise DomainError('invalid', '余量必须是 0–1000000000 的有限数值') from None
            if action == 'restock':
                if traits['unit'] and unit != traits['unit']:
                    raise DomainError('invalid', '补货单位需与原余量单位一致；更正单位请记录余量')
                if traits['quantity'] is not None and quantity <= traits['quantity']:
                    raise DomainError('invalid', '请填写补货后的总余量，需大于原余量')
            parameters['remaining_precision'] = fact(precision)
            parameters['remaining_unit'] = fact(unit)
            if quantity is None:
                parameters.pop('remaining_quantity', None)
            else:
                parameters['remaining_quantity'] = fact(str(quantity))
        return replace_document(ctx, self.target, document, version, self.payload.get('reason'))


def _observation(document):
    traits = consumable_traits(document)
    return traits['quantity'], traits['precision'], traits['unit']


def _rate(item, traits, history):
    """Only adjacent amount observations at least seven calendar days apart count.

    Metadata-only edits do not reset the interval. Increases, unit switches and
    unknown observations break a segment; they are never interpreted as usage.
    """
    previous = None
    used = Decimal(0)
    elapsed = 0
    for row in history:
        observation = _observation(json.loads(row['after_json']) if row['after_json'] else None)
        if previous and observation == previous[1]:
            continue
        # History stamps are UTC; reminders use the server's local calendar.
        stamp = datetime.fromisoformat(row['created_at'].replace('Z', '+00:00')).astimezone().date()
        if previous:
            prior_date, (prior_q, prior_precision, prior_unit) = previous
            q, precision, unit = observation
            days = (stamp - prior_date).days
            if (days >= 7 and prior_q is not None and q is not None and prior_q > q
                    and prior_unit == unit == traits['unit']):
                used += Decimal(str(prior_q)) - Decimal(str(q))
                elapsed += days
        previous = stamp, observation
    if elapsed and used > 0:
        return used / elapsed, 'history', elapsed
    for names, units, duration in DEFAULT_RATES:
        if traits['unit'] in units and any(word in item['name'].casefold() for word in names):
            return Decimal(1) / duration, 'default', 0
    return None, 'unavailable', 0


def _shift(day, days):
    """Very large valid quantities may produce an estimate beyond calendar limits."""
    ordinal = day.toordinal() + days
    return date.fromordinal(ordinal).isoformat() if 1 <= ordinal <= date.max.toordinal() else None


def _profile(item, document, version, history, horizon, today):
    traits = consumable_traits(document)
    q, precision, unit = traits['quantity'], traits['precision'], traits['unit']
    threshold = traits['threshold']
    status, reasons = [], []
    if threshold is None:
        status.append('no_threshold')
        reasons.append('耗材尚未设置补货阈值')
    elif q is None:
        status.append('unverified')
        reasons.append('设有补货阈值，但余量未知，需先估计')
    elif threshold['unit'] != unit:
        status.append('unit_mismatch')
        reasons.append(f"阈值单位 {threshold['unit']} 与余量单位 {unit} 不一致")
    elif q < threshold['quantity'] or threshold['operator'] == '<=' and q == threshold['quantity']:
        status.append('low')
        comparison = '低于' if threshold['operator'] == '<' else '不超过'
        reasons.append(f"{'估计' if precision == 'estimate' else ''}余量 {q:g} {unit}，{comparison}阈值 {threshold['quantity']:g} {threshold['unit']}")
    rate, rate_source, rate_days = _rate(item, traits, history)
    remaining_days = (int((Decimal(str(q)) / rate).to_integral_value(rounding=ROUND_HALF_UP))
                      if rate is not None and q is not None else None)
    runs_out_on = _shift(today, remaining_days) if remaining_days is not None else None
    expires_on = traits['expires_on']
    days_left = (date.fromisoformat(expires_on) - today).days if expires_on else None
    buffer_days = 14 if any(word in item['name'] for word in ('胶', '树脂', '电池')) else 7
    remind_on = None
    expiry_basis = None
    if days_left is not None:
        expiry_basis = 'dynamic' if remaining_days is not None else 'window'
        if days_left < 0:
            status.append('expired')
            reasons.append(f'有效期 {expires_on} 已过期 {-days_left} 天')
        elif remaining_days is not None:
            remind_on = _shift(date.fromisoformat(expires_on), -remaining_days - buffer_days)
            if remaining_days > days_left and days_left - remaining_days - buffer_days <= 0:
                status.append('expiring')
                reasons.append(f'估计还可用 {remaining_days} 天，按当前速度到有效期 {expires_on} 用不完')
        else:
            remind_on = _shift(date.fromisoformat(expires_on), -horizon)
            reasons.append(f'余量未知或没有消耗速度，按 {horizon} 天窗口')
            if days_left <= horizon:
                status.append('expiring')
    replaced = traits['desiccant_replaced_on']
    damp = bool(traits['damp_sensitive'])
    desiccant_due_on = _shift(date.fromisoformat(replaced), 30) if replaced else None
    desiccant_due = damp and (not replaced or (today - date.fromisoformat(replaced)).days >= 30)
    if desiccant_due:
        status.append('desiccant_due')
        reasons.append('干燥剂已满 30 天，请更换' if replaced else '尚无干燥剂更换记录，请检查并记录')
    status.sort(key=lambda code: list(NEEDS).index(code))
    return {
        'id': item['id'], 'name': item['name'], 'category': item['category'],
        'location_id': item['location_id'], 'location': item['location'] or '',
        'version': version, **traits, 'damp_sensitive': damp,
        'status': status or ['ok'], 'needs': [NEEDS[code] for code in status],
        'reason': '；'.join(reasons) or '余量达标', 'attention': bool(status),
        'consumption_rate': float(rate) if rate is not None else None,
        'rate_source': rate_source, 'rate_sample_days': rate_days,
        'remaining_days': remaining_days, 'runs_out_on': runs_out_on,
        'days_left': days_left, 'remind_on': remind_on, 'buffer_days': buffer_days,
        'expiry_basis': expiry_basis, 'desiccant_due': desiccant_due,
        'desiccant_due_on': desiccant_due_on, 'damp_hint': '打印前先烘干' if damp else '',
    }


def list_consumables(conn, *, horizon=30, mode='attention', category='', today=None):
    if type(horizon) is not int or not 1 <= horizon <= 365:
        raise DomainError('invalid', 'days 必须是 1–365 的整数')
    if mode not in ('attention', 'all', 'restock', 'expiry', 'moisture'):
        raise DomainError('invalid', 'filter 只能是 attention、all、restock、expiry 或 moisture')
    today = today or date.today()
    histories = defaultdict(list)
    for row in conn.execute('''SELECT h.* FROM attribute_history h JOIN items i ON i.id=h.item_id
                               WHERE i.category=? ORDER BY h.created_at,h.id''', (CONSUMABLE_CATEGORY,)):
        histories[row['item_id']].append(row)
    tracked = []
    for item in conn.execute('''SELECT i.*, l.name AS location, a.document, a.version AS attribute_version
                               FROM items i LEFT JOIN item_attributes a ON a.item_id=i.id
                               LEFT JOIN locations l ON l.id=i.location_id
                               WHERE i.category=? AND i.condition NOT IN ('disposed','incoming')''',
                             (CONSUMABLE_CATEGORY,)):
        if category and category.casefold() not in item['category'].casefold():
            continue
        tracked.append(_profile(item, json.loads(item['document']) if item['document'] else None,
                               item['attribute_version'] or 0, histories[item['id']], horizon, today))
    tracked.sort(key=lambda row: (not row['attention'], min((list(NEEDS).index(s) for s in row['status'] if s in NEEDS), default=len(NEEDS)), row['name'].casefold()))
    summary = {code: sum(code in row['status'] for row in tracked) for code in NEEDS}
    summary.update(total=len(tracked), attention=sum(row['attention'] for row in tracked))
    selected = {'restock': {'low', 'unverified', 'unit_mismatch', 'no_threshold'},
                'expiry': {'expired', 'expiring'}, 'moisture': {'desiccant_due'}}
    items = [row for row in tracked if mode == 'all' or
             mode == 'attention' and row['attention'] or
             set(row['status']) & selected.get(mode, set())]
    return {'horizon_days': horizon, 'items': items, 'summary': summary}
