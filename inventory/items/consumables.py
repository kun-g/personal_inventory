"""Consumable actions and read projection over the existing attribute documents.

Remaining amounts are independent of stock counts/project balances. No ledger or
second profile is stored: attribute_history supplies the dated observations.
"""
import copy
import json
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

from inventory.items.attribute_schema import CONSUMABLE_CATEGORY, consumable_traits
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
                if quantity <= 0:
                    raise DomainError('invalid', '补货后的总余量必须大于 0')
                if traits['unit'] and unit != traits['unit']:
                    raise DomainError('invalid', '补货单位需与原余量单位一致；更正单位请记录余量')
                observations = _observations(_histories(ctx.conn, self.target)[self.target])
                rate, _, _ = _rate(item, traits, observations)
                current_q, _, _ = _estimate(current, observations, rate, date.today())
                if current_q is not None and Decimal(str(quantity)) <= current_q:
                    raise DomainError('invalid', '请填写补货后的总余量，需大于当前估计余量')
            parameters['remaining_precision'] = fact(precision)
            parameters['remaining_unit'] = fact(unit)
            if quantity is None:
                parameters.pop('remaining_quantity', None)
            else:
                parameters['remaining_quantity'] = fact(str(quantity))
        return {**replace_document(ctx, self.target, document, version, self.payload.get('reason')),
                'consumable_action': action}


def _observation(document):
    traits = consumable_traits(document)
    return traits['quantity'], traits['precision'], traits['unit']


def _observations(history):
    """Reconstruct the effective observation branch, including undo/redo.

    Receipts identify explicit same-value observations and revert targets. Each
    revert restores the timeline before its target, just as it restores that
    attribute document. Same-day corrections replace that day's observation.
    """
    active, states_before, processed = [], {}, []
    for row in history:
        states_before[row['id']] = active[:]
        before = json.loads(row['before_json']) if row['before_json'] else None
        after = json.loads(row['after_json']) if row['after_json'] else None
        if row['operation_kind'] == 'attributes_revert':
            target = row['reverted_history_id']
            if target is None:
                # Pre-F6 receipts have no target: only a unique matching snapshot
                # proves the old branch; ambiguous legacy data starts afresh.
                matches = [entry['id'] for entry in processed
                           if (json.loads(entry['before_json']) if entry['before_json'] else None) == after]
                target = matches[0] if len(matches) == 1 else None
            active = states_before.get(target, [])[:]
        elif (row['consumable_action'] in ('record_remaining', 'restock')
              or _observation(after) != _observation(before)):
            stamp = datetime.fromisoformat(row['created_at'].replace('Z', '+00:00')).astimezone().date()
            restocked = row['consumable_action'] == 'restock'
            if active and active[-1][0] == stamp:
                restocked = restocked or active[-1][2]
                active = active[:-1]
            active.append((stamp, _observation(after), restocked))
        processed.append(row)
    return active


def _rate(item, traits, observations):
    """Accumulate frequent observations until a seven-day segment is available.

    An unchanged baseline is a fresh observation. Partial declines retain their
    anchor; replenishment, unit switches and unknown amounts reset it.
    """
    anchor = previous = None
    used = Fraction(0)
    elapsed = 0
    for stamp, observation, restocked in observations:
        q, _, unit = observation
        if (restocked or previous is None or q is None or previous[1][0] is None
                or unit != previous[1][2] or q > previous[1][0]):
            anchor = (stamp, observation)
        else:
            days = (stamp - anchor[0]).days
            start_q = anchor[1][0]
            if q == start_q:
                anchor = (stamp, observation)
            elif days >= 7:
                if unit == traits['unit']:
                    used += Fraction(str(start_q)) - Fraction(str(q))
                    elapsed += days
                anchor = (stamp, observation)
        previous = (stamp, observation)
    if elapsed and used > 0:
        return used / elapsed, 'history', elapsed
    for names, units, duration in DEFAULT_RATES:
        if traits['unit'] in units and any(word in item['name'].casefold() for word in names):
            return Fraction(1, duration), 'default', 0
    return None, 'unavailable', 0


def _shift(day, days):
    """Very large valid quantities may produce an estimate beyond calendar limits."""
    ordinal = day.toordinal() + days
    return date.fromordinal(ordinal).isoformat() if 1 <= ordinal <= date.max.toordinal() else None


def _estimate(document, observations, rate, today):
    observed_q, _, _ = _observation(document)
    observed_on = (observations[-1][0] if observations and observations[-1][1] == _observation(document)
                   else None)
    age = max(0, (today - observed_on).days) if observed_on else 0
    projected = rate is not None and observed_q is not None and age > 0
    decimal_rate = Decimal(rate.numerator) / rate.denominator if projected else None
    q = (max(Decimal(0), Decimal(str(observed_q)) - decimal_rate * age) if projected else
         Decimal(str(observed_q)) if observed_q is not None else None)
    return q, observed_on, projected


def _profile(item, document, version, history, horizon, today):
    traits = consumable_traits(document)
    observed_q, precision, unit = traits['quantity'], traits['precision'], traits['unit']
    observations = _observations(history)
    rate, rate_source, rate_days = _rate(item, traits, observations)
    q, observed_on, projected = _estimate(document, observations, rate, today)
    if projected:
        precision = 'estimate'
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
    elif (q < Decimal(str(threshold['quantity'])) or
          threshold['operator'] == '<=' and q == Decimal(str(threshold['quantity']))):
        status.append('low')
        comparison = '低于' if threshold['operator'] == '<' else '不超过'
        reasons.append(f"{'估计' if precision == 'estimate' else ''}余量 {q:.6g} {unit}，{comparison}阈值 {threshold['quantity']:g} {threshold['unit']}")
    # Round the exact duration once for both the deadline and the countdown.
    # Subtracting whole calendar days commutes with half-up rounding; dividing
    # a decayed quantity by an approximate recurring rate can lose the half day.
    total_days = (int(Fraction(str(observed_q)) / rate + Fraction(1, 2))
                  if rate is not None and observed_q is not None else None)
    age = max(0, (today - observed_on).days) if observed_on else 0
    remaining_days = max(0, total_days - age) if total_days is not None else None
    runs_out_on = _shift(observed_on, total_days) if observed_on and total_days is not None else None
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
            if days_left - remaining_days - buffer_days <= 0:
                status.append('expiring')
                reasons.append(f'估计还可用 {remaining_days} 天，已到有效期 {expires_on} 前的提醒日（含 {buffer_days} 天缓冲）')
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
        'quantity': float(q) if q is not None else None, 'precision': precision,
        'observed_quantity': observed_q, 'observed_precision': traits['precision'],
        'observed_on': observed_on.isoformat() if observed_on else None, 'projected': projected,
        'status': status or ['ok'], 'needs': [NEEDS[code] for code in status],
        'reason': '；'.join(reasons) or '余量达标', 'attention': bool(status),
        'consumption_rate': float(rate) if rate is not None else None,
        'rate_source': rate_source, 'rate_sample_days': rate_days,
        'remaining_days': remaining_days, 'runs_out_on': runs_out_on,
        'days_left': days_left, 'remind_on': remind_on, 'buffer_days': buffer_days,
        'expiry_basis': expiry_basis, 'desiccant_due': desiccant_due,
        'desiccant_due_on': desiccant_due_on, 'damp_hint': '打印前先烘干' if damp else '',
    }


def _histories(conn, item_id=None):
    histories = defaultdict(list)
    for row in conn.execute('''SELECT h.*, o.kind AS operation_kind,
                                      json_extract(o.result,'$.consumable_action') AS consumable_action,
                                      json_extract(o.result,'$.reverted_history_id') AS reverted_history_id
                               FROM attribute_history h JOIN items i ON i.id=h.item_id
                               LEFT JOIN operations o ON o.item_id=h.item_id
                                 AND o.kind IN ('attributes','attributes_revert','consumables.action')
                                 AND json_extract(o.result,'$.history_id')=h.id
                               WHERE i.category=? AND (? IS NULL OR h.item_id=?) ORDER BY h.id''',
                            (CONSUMABLE_CATEGORY, item_id, item_id)):
        histories[row['item_id']].append(row)
    return histories


def list_consumables(conn, *, horizon=30, mode='attention', today=None):
    if type(horizon) is not int or not 1 <= horizon <= 365:
        raise DomainError('invalid', 'days 必须是 1–365 的整数')
    if mode not in ('attention', 'all', 'restock', 'expiry', 'moisture'):
        raise DomainError('invalid', 'filter 只能是 attention、all、restock、expiry 或 moisture')
    today = today or date.today()
    histories = _histories(conn)
    tracked = []
    for item in conn.execute('''SELECT i.*, l.name AS location, a.document, a.version AS attribute_version
                               FROM items i LEFT JOIN item_attributes a ON a.item_id=i.id
                               LEFT JOIN locations l ON l.id=i.location_id
                               WHERE i.category=? AND i.condition NOT IN ('disposed','incoming')''',
                             (CONSUMABLE_CATEGORY,)):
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
