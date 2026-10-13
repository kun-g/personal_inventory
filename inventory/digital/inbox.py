"""Inbox import plan. External agents write structured JSON; free text is never parsed.

A row is identified by (inbox source, source_id). Rows imported before are not
overwritten; only new charges are added. Rows that look like an existing holding
are listed, not merged. Bad rows are reported with a reason and skipped.
"""
import hashlib
import json
import uuid

from inventory.errors import DomainError
from inventory.items.service import item_brief
from inventory.values import identifier
from . import store
from .reports import name_reason
from .rules import FIELDS, currency, day, invalid, masked_number, money, record, text

FORMAT = 'digital-holdings-inbox'
ROW_FIELDS = frozenset(FIELDS) | {'source_id', 'charges', 'not_duplicate_of'}
CHARGE_FIELDS = frozenset(('source_id', 'charged_on', 'amount', 'currency', 'source'))
MAX_ROWS = 2000


def holding_id(source, source_id):
    """Deterministic, so a preview shows the id the import will create."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'digital-inbox:' + json.dumps([source, source_id], ensure_ascii=False)))


def _digest(holding, charges):
    body = json.dumps({'holding': holding, 'charges': charges}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def _charge(raw, holding, seen):
    if not isinstance(raw, dict) or set(raw) - CHARGE_FIELDS:
        raise invalid('charges 每条只能有：' + '、'.join(sorted(CHARGE_FIELDS)), 'charges')
    charge = {'charged_on': day(raw.get('charged_on'), 'charges.charged_on'),
              'amount': money(raw.get('amount'), 'charges.amount', required=True),
              'currency': currency(raw.get('currency') or holding['currency'], 'charges.currency'),
              'source': text(raw.get('source'), 'charges.source', 200)}
    if charge['charged_on'] is None:
        raise invalid('扣费记录需要 charged_on', 'charges.charged_on')
    key = text(raw.get('source_id'), 'charges.source_id', 120) or '|'.join(
        (charge['charged_on'], charge['amount'], charge['currency']))
    if key in seen:
        raise invalid('同一行的扣费记录重复', 'charges.source_id')
    seen.add(key)
    return dict(charge, source_key=key)


def parse(inbox):
    """(source, rows, errors). Only the envelope can reject the whole file."""
    if not isinstance(inbox, dict) or inbox.get('format') != FORMAT or inbox.get('version') != 1:
        raise DomainError('invalid', f'收件箱需要 format={FORMAT}、version=1 的 JSON 对象')
    source = text(inbox.get('source'), 'source', 120, required=True)
    rows = inbox.get('holdings')
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise DomainError('invalid', f'holdings 需要最多 {MAX_ROWS} 行的列表')
    parsed, errors, seen = [], [], set()
    for index, raw in enumerate(rows, 1):
        source_id = raw.get('source_id') if isinstance(raw, dict) and isinstance(raw.get('source_id'), str) else None
        try:
            if not isinstance(raw, dict):
                raise invalid('每行需要一个 JSON 对象', 'row')
            unknown = set(raw) - ROW_FIELDS
            if unknown:
                raise invalid('不支持的字段：' + '、'.join(sorted(unknown)), sorted(unknown)[0])
            source_id = text(raw.get('source_id'), 'source_id', 120, required=True)
            if source_id in seen:
                raise invalid('source_id 在文件里重复', 'source_id')
            holding = record({key: raw[key] for key in FIELDS if key in raw})
            if not isinstance(raw.get('charges', []), list):
                raise invalid('charges 需要列表', 'charges')
            keys = set()
            charges = [_charge(charge, holding, keys) for charge in raw.get('charges', [])]
            if charges and max(c['charged_on'] for c in charges) > (holding['last_charged_on'] or ''):
                holding['last_charged_on'] = max(c['charged_on'] for c in charges)
            not_duplicate_of = raw.get('not_duplicate_of', [])
            if not isinstance(not_duplicate_of, list):
                raise invalid('not_duplicate_of 需要记录编号列表', 'not_duplicate_of')
            parsed.append({'row': index, 'source_id': source_id, 'holding': holding, 'charges': charges,
                           'not_duplicate_of': {identifier(value) for value in not_duplicate_of},
                           'digest': _digest(holding, charges)})
            seen.add(source_id)
        except DomainError as exc:
            errors.append({'row': index, 'source_id': source_id, 'field': exc.details.get('field'),
                           'error': exc.message})
    return source, parsed, errors


def _label(row):
    entry = {'row': row['row'], 'source_id': row['source_id'], 'name': row['holding']['name']}
    if row['holding']['phone'] and row['holding']['phone']['number']:
        entry['number'] = masked_number(row['holding']['phone']['number'])
    return entry


def plan(conn, inbox, *, stored=True):
    """(report, actions). conn may be None (no store yet); stored=False means not migrated yet."""
    source, rows, errors = parse(inbox)
    existing = store.all_holdings(conn) if conn is not None and stored else []
    imported = {(h['source'], h['source_id']): h for h in existing if h['source'] is not None}
    known = [(h['id'], h['name'], h['phone'] and h['phone']['number']) for h in existing]
    report = {'source': source, 'applied': False, 'created': [], 'unchanged': [], 'differs': [],
              'duplicates': [], 'errors': errors}
    actions, added, repeated = [], 0, 0
    for row in rows:
        holding = row['holding']
        current = imported.get((source, row['source_id']))
        if current is not None:
            fresh = [c for c in row['charges'] if not store.charge_exists(conn, current['id'], c['source_key'])]
            added, repeated = added + len(fresh), repeated + len(row['charges']) - len(fresh)
            if fresh:
                actions.append(('charges', current['id'], fresh))
            entry = dict(_label(row), id=current['id'], charges_added=len(fresh))
            fields = [key for key in FIELDS if current[key] != holding[key]]
            if current['source_digest'] == row['digest'] or not fields:
                report['unchanged'].append(entry)
            else:
                report['differs'].append(dict(entry, fields=fields))
            continue
        if holding['item_id'] is not None and (conn is None or item_brief(conn, holding['item_id']) is None):
            errors.append({'row': row['row'], 'source_id': row['source_id'], 'field': 'item_id',
                           'error': '关联的实物不存在'})
            continue
        number = holding['phone'] and holding['phone']['number']  # None for a line whose number comes later
        matches = []
        for other_id, name, other_number in known:
            same_number = bool(number) and number == other_number
            reason = '号码相同' if same_number else name_reason(holding['name'], name)
            # One number belongs to one holding; not_duplicate_of only overrides a name match.
            if reason and (same_number or other_id not in row['not_duplicate_of']):
                matches.append({'id': other_id, 'name': name, 'reason': reason})
        if matches:
            report['duplicates'].append(dict(_label(row), matches=matches))
            continue
        new_id = holding_id(source, row['source_id'])
        known.append((new_id, holding['name'], number))
        actions.append(('create', new_id, row))
        added += len(row['charges'])
        report['created'].append(dict(_label(row), id=new_id, charges_added=len(row['charges'])))
    errors.sort(key=lambda error: error['row'])
    report['counts'] = {'rows': len(inbox['holdings']),
                        'created': len(report['created']), 'unchanged': len(report['unchanged']),
                        'differs': len(report['differs']), 'duplicates': len(report['duplicates']),
                        'errors': len(errors), 'charges_added': added, 'charges_unchanged': repeated}
    return report, actions
