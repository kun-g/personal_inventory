"""Location inspection commands. Item changes share this operation; they do not open another receipt.

Confirming a place, recording usage, placing a found item, reverting an audit, and
deciding an idle candidate are commands. HTTP and MCP only build the command and
call inventory.operations.apply. Audit tables are written here. Item rows and
history go through the items service inside the same transaction. Intent rows on
an audit-created item are cleared through the projects service in that transaction.
"""
import json
import uuid
from datetime import datetime, timedelta

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.db import immediate
from inventory.errors import NOT_FOUND_MESSAGE, DomainError
from inventory.items.service import (USAGE_CODES, apply_item_changes, ensure_usage_frequency,
                                     insert_item, item_dict, usage_label)
from inventory.locations.service import SYSTEM_TYPES
from inventory.projects.service import clear_item_intents
from inventory.values import identifier, now, text

LINE_FIELDS = {'item_id', 'result', 'note', 'usage'}
EXTRA_FIELDS = {'name', 'note', 'photos', 'observation_id'}
RECORD_FIELDS = frozenset({'operation_id', 'reason', 'lines', 'extras'})
REVERT_FIELDS = frozenset({'operation_id', 'reason'})
PLACE_FIELDS = frozenset({'operation_id', 'reason', 'location_id'})
IDLE_FIELDS = frozenset({'operation_id', 'reason', 'item_id', 'location_id', 'action'})
IDLE_ACTIONS = {'keep': '保留', 'give': '送人', 'sell': '卖掉', 'discard': '丢弃'}
IDLE_MIN_DAYS = 90
KEEP_PREFIX = '复盘：'
DISPOSE_PREFIX = '处置：'
DEFAULT_INTERVAL_DAYS = 90
FREQUENT_INTERVAL_DAYS = 30
FREQUENT_CHANGE_THRESHOLD = 5
FREQUENT_WINDOW_DAYS = 30
CONFIRM_AFTER_DAYS = 180
CONFIRM_HINT = '已超过 180 天仍未找到。请确认是否处理；不会自动改状态。'
RULE = {'default_days': DEFAULT_INTERVAL_DAYS, 'frequent_days': FREQUENT_INTERVAL_DAYS,
        'frequent_threshold': FREQUENT_CHANGE_THRESHOLD, 'window_days': FREQUENT_WINDOW_DAYS,
        'confirm_after_days': CONFIRM_AFTER_DAYS, 'idle_min_days': IDLE_MIN_DAYS}


def ensure_schema(conn):
    with immediate(conn):
        conn.execute('''CREATE TABLE IF NOT EXISTS location_audits(
            id TEXT PRIMARY KEY, location_id TEXT NOT NULL, status TEXT NOT NULL,
            reason TEXT NOT NULL, interval_days INTEGER NOT NULL, completed_at TEXT NOT NULL,
            reverted_at TEXT, present_count INTEGER NOT NULL, missing_count INTEGER NOT NULL,
            extra_created_count INTEGER NOT NULL, extra_pending_count INTEGER NOT NULL)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS location_audit_lines(
            id INTEGER PRIMARY KEY, audit_id TEXT NOT NULL, location_id TEXT NOT NULL,
            kind TEXT NOT NULL, item_id TEXT, observation_id TEXT, name TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, resolved_by TEXT,
            created_at TEXT NOT NULL, usage_before TEXT, usage_after TEXT)''')
        conn.execute('''CREATE INDEX IF NOT EXISTS location_audits_loc
            ON location_audits(location_id, status, completed_at)''')
        conn.execute('''CREATE INDEX IF NOT EXISTS location_audit_lines_open
            ON location_audit_lines(location_id, status, kind)''')
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(location_audit_lines)')}
        if 'usage_before' not in columns:
            conn.execute('ALTER TABLE location_audit_lines ADD COLUMN usage_before TEXT')
        if 'usage_after' not in columns:
            conn.execute('ALTER TABLE location_audit_lines ADD COLUMN usage_after TEXT')
        ensure_usage_frequency(conn)


def _fail(code, message, **details):
    raise DomainError(code, message, details=details)


def _body(payload, allowed, *, extra=frozenset()):
    if not isinstance(payload, dict) or set(payload) - allowed - extra:
        _fail('audit_invalid', '请求里有无法识别的字段')
    return dict(payload)


def _reason_text(payload, message):
    cleaned = text(payload.get('reason', ''), 250)
    if not cleaned:
        _fail('audit_invalid', message)
    return cleaned


def _child_id(operation_id, name):
    return str(uuid.uuid5(uuid.UUID(operation_id), name))


def _due_at(completed_at, interval_days):
    return (datetime.fromisoformat(completed_at) + timedelta(days=interval_days)).isoformat()


def _held_days(created_at, stamp):
    return (datetime.fromisoformat(stamp) - datetime.fromisoformat(created_at)).days


def _system_of(location):
    return location.get('system_type') or SYSTEM_TYPES.get(location['id'])


def _blocked_reason(location):
    system = _system_of(location)
    if system == 'unlocated':
        return '未定位不是一个能走过去的地方。先把物品归到具体位置，再按位置巡检。'
    if system == 'carry':
        return '随身 / 在用没有固定存放点，不做在位巡检。'
    return None


def _location(conn, loc_id):
    row = conn.execute('SELECT * FROM locations WHERE id=?', (loc_id,)).fetchone()
    if not row:
        raise DomainError('not_found', NOT_FOUND_MESSAGE)
    return dict(row)


def _change_counts(conn, stamp):
    """Item arrivals and departures in the window. An in-place edit does not count."""
    cutoff = (datetime.fromisoformat(stamp) - timedelta(days=FREQUENT_WINDOW_DAYS)).isoformat()
    counts = {}
    rows = conn.execute('SELECT before_json, after_json FROM history WHERE created_at>=?', (cutoff,))
    for row in rows:
        before = json.loads(row['before_json']) if row['before_json'] else None
        after = json.loads(row['after_json'])
        before_loc = before.get('location_id') if before else None
        after_loc = after.get('location_id')
        if before_loc == after_loc:
            continue
        if before_loc:
            counts[before_loc] = counts.get(before_loc, 0) + 1
        if after_loc and after_loc != before_loc:
            counts[after_loc] = counts.get(after_loc, 0) + 1
    return counts


def _interval_for(change_count):
    if change_count >= FREQUENT_CHANGE_THRESHOLD:
        return FREQUENT_INTERVAL_DAYS
    return DEFAULT_INTERVAL_DAYS


def _due_state(last, interval, stamp):
    if last is None:
        return True, 'never', None
    next_due = _due_at(last['completed_at'], interval)
    due = datetime.fromisoformat(next_due) <= datetime.fromisoformat(stamp)
    return due, ('overdue' if due else 'scheduled'), next_due


def _latest_completed(conn, loc_id):
    return conn.execute(
        '''SELECT * FROM location_audits WHERE location_id=? AND status='completed'
           ORDER BY completed_at DESC, id DESC LIMIT 1''', (loc_id,)).fetchone()


def _expected_items(conn, loc_id):
    rows = conn.execute(
        '''SELECT * FROM items WHERE location_id=? AND condition NOT IN ('disposed', 'incoming')
           ORDER BY created_at, id''', (loc_id,)).fetchall()
    return [item_dict(row) for row in rows]


def _resident_count(conn, loc_id):
    return conn.execute(
        '''SELECT COUNT(*) FROM items WHERE location_id=? AND condition NOT IN ('disposed', 'incoming')''',
        (loc_id,)).fetchone()[0]


def _lineage(conn, location):
    names, seen, cursor = [], set(), location
    while cursor and cursor['id'] not in seen:
        seen.add(cursor['id'])
        names.append(cursor['name'])
        parent_id = cursor.get('parent_id')
        if not parent_id:
            break
        parent = conn.execute('SELECT * FROM locations WHERE id=?', (parent_id,)).fetchone()
        cursor = dict(parent) if parent else None
    return list(reversed(names))


def _counts_of(audit):
    return {'present': audit['present_count'], 'missing': audit['missing_count'],
            'extra_created': audit['extra_created_count'], 'extra_pending': audit['extra_pending_count']}


def _audit_brief(audit):
    return {'id': audit['id'], 'status': audit['status'], 'reason': audit['reason'],
            'interval_days': audit['interval_days'], 'completed_at': audit['completed_at'],
            'reverted_at': audit['reverted_at'],
            'next_due_at': _due_at(audit['completed_at'], audit['interval_days']),
            'counts': _counts_of(audit)}


def _open_missing_ids(conn, loc_id):
    rows = conn.execute(
        '''SELECT item_id FROM location_audit_lines
           WHERE location_id=? AND kind='missing' AND status='open' ''', (loc_id,)).fetchall()
    return {row['item_id'] for row in rows}


def _project_busy_ids(conn):
    """Reservations and holds. An intent row does not take the item off the idle list."""
    if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_commitments'").fetchone():
        return set()
    rows = conn.execute(
        "SELECT item_id FROM stock_commitments WHERE bucket IN ('reserved', 'held')").fetchall()
    return {row['item_id'] for row in rows}


def _idle_of(item, stamp, missing_ids, busy_ids=()):
    """Present, rarely used, idle for one default cycle, and not reserved or held."""
    if (item['id'] in missing_ids or item['id'] in busy_ids
            or item['condition'] in ('disposed', 'incoming')):
        return None
    usage = item.get('usage_frequency')
    if usage not in ('rare', 'unused'):
        return None
    days = _held_days(item['created_at'], stamp)
    if days < IDLE_MIN_DAYS:
        return None
    return {'item_id': item['id'], 'name': item['name'], 'usage': usage,
            'usage_label': usage_label(usage), 'held_days': days, 'created_at': item['created_at'],
            'actions': [{'action': action, 'label': label} for action, label in IDLE_ACTIONS.items()]}


def _idle_candidates(conn, loc_id, stamp):
    missing_ids = _open_missing_ids(conn, loc_id)
    busy_ids = _project_busy_ids(conn)
    return [row for item in _expected_items(conn, loc_id)
            if (row := _idle_of(item, stamp, missing_ids, busy_ids))]


def _note_with(notes, prefix, line):
    """Replace one class of review line and keep every other line of the note."""
    rows = (notes or '').splitlines()
    replaced, kept = False, []
    for row in rows:
        if row.startswith(prefix):
            if not replaced:
                kept.append(line)
                replaced = True
            continue
        kept.append(row)
    if not replaced:
        if kept and kept[-1] == '':
            kept.pop()
        kept.append(line)
    return '\n'.join(kept).strip('\n')


def _insert_line(conn, audit_id, loc_id, kind, name, status, stamp, item_id=None,
                 observation_id=None, note='', resolved_by=None, usage_before=None, usage_after=None):
    return conn.execute('''INSERT INTO location_audit_lines
        (audit_id,location_id,kind,item_id,observation_id,name,note,status,resolved_by,created_at,
         usage_before,usage_after)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
        (audit_id, loc_id, kind, item_id, observation_id, name, note, status, resolved_by, stamp,
         usage_before, usage_after)).lastrowid


def _close_item_here(conn, loc_id, item_id, resolved_by):
    rows = conn.execute(
        '''SELECT id FROM location_audit_lines
           WHERE location_id=? AND item_id=? AND kind='missing' AND status='open' ''',
        (loc_id, item_id)).fetchall()
    if rows:
        conn.execute(
            '''UPDATE location_audit_lines SET status='closed', resolved_by=?
               WHERE location_id=? AND item_id=? AND kind='missing' AND status='open' ''',
            (resolved_by, loc_id, item_id))
    return [row['id'] for row in rows]


def _close_line(conn, line_id, resolved_by):
    rows = conn.execute('SELECT id FROM location_audit_lines WHERE id=?', (line_id,)).fetchall()
    if rows:
        conn.execute(
            "UPDATE location_audit_lines SET status='closed', resolved_by=? WHERE id=?",
            (resolved_by, line_id))
    return [row['id'] for row in rows]


def _close_item_anywhere(conn, item_id, resolved_by):
    rows = conn.execute(
        '''SELECT id FROM location_audit_lines
           WHERE item_id=? AND kind='missing' AND status='open' ''', (item_id,)).fetchall()
    if rows:
        conn.execute(
            '''UPDATE location_audit_lines SET status='closed', resolved_by=?
               WHERE item_id=? AND kind='missing' AND status='open' ''',
            (resolved_by, item_id))
    return [row['id'] for row in rows]


def _missing_finding(conn, row, stamp, *, with_place=False):
    current = conn.execute('SELECT location_id, name, condition FROM items WHERE id=?',
                           (row['item_id'],)).fetchone()
    opened = datetime.fromisoformat(row['created_at'])
    moment = datetime.fromisoformat(stamp)
    needs = opened + timedelta(days=CONFIRM_AFTER_DAYS) < moment
    body = {'id': row['id'], 'kind': 'missing', 'item_id': row['item_id'], 'name': row['name'],
            'note': row['note'], 'audit_id': row['audit_id'], 'opened_at': row['created_at'],
            'age_days': (moment - opened).days, 'needs_confirmation': needs,
            'confirmation_hint': CONFIRM_HINT if needs else None,
            'current_location_id': current['location_id'] if current else None,
            'still_here': bool(current and current['location_id'] == row['location_id']),
            'condition': current['condition'] if current else None}
    if with_place:
        location = conn.execute('SELECT * FROM locations WHERE id=?', (row['location_id'],)).fetchone()
        current_name = None
        if current:
            current_name = conn.execute('SELECT name FROM locations WHERE id=?',
                                        (current['location_id'],)).fetchone()
        body.update(location_id=row['location_id'],
                    location_name=location['name'] if location else None,
                    path=_lineage(conn, dict(location)) if location else [],
                    current_location_name=current_name['name'] if current_name else None)
    return body


def _lines(raw):
    if not isinstance(raw, list):
        _fail('audit_invalid', '请提交本次应有物品的在位清单')
    parsed = []
    for row in raw:
        if not isinstance(row, dict) or set(row) - LINE_FIELDS:
            _fail('audit_invalid', '清单里有无法识别的字段')
        result = row.get('result')
        if result not in ('present', 'missing'):
            _fail('audit_invalid', '每件物品只能标为在或不在')
        if 'usage' in row and row.get('usage') is not None:
            usage = row.get('usage')
            if not isinstance(usage, str) or usage not in USAGE_CODES:
                _fail('audit_invalid', '使用频率只能是常用、偶尔、很少、没用过，也可以不填')
            usage = USAGE_CODES[usage]
        else:
            usage = None
        item = {'item_id': identifier(row.get('item_id')), 'result': result,
                'note': text(row.get('note', ''), 500)}
        if usage:
            item['usage'] = usage
        parsed.append(item)
    return parsed


def _extras(raw):
    if not isinstance(raw, list):
        _fail('audit_invalid', '多出来的物品需为列表')
    parsed, seen = [], set()
    for row in raw:
        if not isinstance(row, dict) or set(row) - EXTRA_FIELDS:
            _fail('audit_invalid', '多出来的物品含无法识别的字段')
        photos = row.get('photos', [])
        if not isinstance(photos, list):
            _fail('audit_invalid', '多出来的物品照片需为列表')
        observation_id = row.get('observation_id') or None
        if observation_id:
            observation_id = identifier(observation_id)
            if observation_id in seen:
                _fail('audit_invalid', '同一次巡检里多出物品的编号重复')
            seen.add(observation_id)
        parsed.append({'name': text(row.get('name', ''), 150), 'note': text(row.get('note', ''), 500),
                       'photos': photos, 'observation_id': observation_id})
    return parsed


def plan(conn, loc_id):
    location = _location(conn, loc_id)
    reason = _blocked_reason(location)
    expected = [] if reason else _expected_items(conn, loc_id)
    stamp = now()
    open_rows = conn.execute(
        '''SELECT * FROM location_audit_lines WHERE location_id=? AND status='open' ORDER BY id''',
        (loc_id,)).fetchall()
    findings = []
    for row in open_rows:
        if row['kind'] == 'missing':
            findings.append(_missing_finding(conn, row, stamp))
        elif row['kind'] == 'extra_pending':
            findings.append({'kind': 'extra_pending', 'observation_id': row['observation_id'],
                             'name': row['name'], 'note': row['note'], 'audit_id': row['audit_id']})
    children = []
    for child in conn.execute('SELECT * FROM locations WHERE parent_id=? ORDER BY code, name', (loc_id,)):
        children.append({'id': child['id'], 'name': child['name'], 'code': child['code'],
                         'archived': bool(child['archived']),
                         'auditable_count': _resident_count(conn, child['id'])})
    audits = [dict(row) for row in conn.execute(
        'SELECT * FROM location_audits WHERE location_id=? ORDER BY completed_at DESC, id DESC', (loc_id,))]
    last = next((row for row in audits if row['status'] == 'completed'), None)
    if reason:
        due, due_reason, next_due = False, 'not_auditable', None
        interval, changes = None, 0
    else:
        changes = _change_counts(conn, stamp).get(loc_id, 0)
        interval = _interval_for(changes)
        due, due_reason, next_due = _due_state(last, interval, stamp)
    warnings = []
    if location['archived'] and not reason:
        warnings.append({'code': 'location_archived', 'message': '该位置已归档。巡检仍记在这个位置上，不会因此删除或恢复归档。'})
    by_item = {row['item_id'] for row in open_rows if row['kind'] == 'missing'}
    return {'location_id': loc_id, 'name': location['name'], 'code': location['code'],
            'path': _lineage(conn, location), 'archived': bool(location['archived']),
            'system_type': location.get('system_type'), 'auditable': reason is None,
            'blocked_reason': reason, 'warnings': warnings, 'scope': 'direct',
            'qr_query': 'location=' + loc_id,
            'resident_count': len(expected) if not reason else _resident_count(conn, loc_id),
            'expected': [{'item_id': item['id'], 'name': item['name'], 'model': item['model'],
                          'category': item['category'], 'quantity': item['quantity'],
                          'precision': item['precision'], 'unit': item['unit'],
                          'identity': item['identity'], 'condition': item['condition'],
                          'photo_count': len(item['photos']),
                          'usage': item.get('usage_frequency'),
                          'usage_label': usage_label(item.get('usage_frequency')),
                          'open_missing': item['id'] in by_item} for item in expected],
            'open_findings': findings, 'children': children,
            'idle_candidates': [] if reason else _idle_candidates(conn, loc_id, stamp),
            'last_audit': _audit_brief(last) if last else None, 'due': due, 'due_reason': due_reason,
            'interval_days': interval, 'change_count': changes, 'next_due_at': next_due,
            'recent': [_audit_brief(row) for row in audits[:8]]}


def due_locations(conn):
    stamp = now()
    counts = _change_counts(conn, stamp)
    due_rows = []
    for row in conn.execute('SELECT * FROM locations ORDER BY code, name'):
        location = dict(row)
        if _blocked_reason(location):
            continue
        changes = counts.get(location['id'], 0)
        interval = _interval_for(changes)
        last = _latest_completed(conn, location['id'])
        due, due_reason, next_due = _due_state(last, interval, stamp)
        if not due:
            continue
        due_rows.append({
            'location_id': location['id'], 'name': location['name'], 'code': location['code'],
            'path': _lineage(conn, location), 'archived': bool(location['archived']),
            'due': True, 'due_reason': due_reason, 'interval_days': interval,
            'change_count': changes, 'next_due_at': next_due,
            'resident_count': _resident_count(conn, location['id']),
            'open_missing_count': conn.execute(
                '''SELECT COUNT(*) FROM location_audit_lines
                   WHERE location_id=? AND kind='missing' AND status='open' ''',
                (location['id'],)).fetchone()[0],
            'last_completed_at': last['completed_at'] if last else None})
    due_rows.sort(key=lambda row: (0 if row['due_reason'] == 'overdue' else 1,
                                   row['next_due_at'] or '', -row['resident_count'], row['name']))
    return {'rule': RULE, 'locations': due_rows}


def findings(conn):
    stamp = now()
    rows = conn.execute(
        '''SELECT * FROM location_audit_lines WHERE kind='missing' AND status='open'
           ORDER BY created_at, id''').fetchall()
    return {'findings': [_missing_finding(conn, row, stamp, with_place=True) for row in rows]}


class RecordLocationAudit(Command):
    uuid_target = True
    fields = RECORD_FIELDS
    kind = 'location_audit.record'
    conflict = '该巡检编号已用于其他内容'

    def __init__(self, payload, *, target=None):
        payload = _body(payload, self.fields)
        payload['reason'] = _reason_text(payload, '请填写巡检原因')
        if 'lines' not in payload:
            _fail('audit_invalid', '请提交本次应有物品的在位清单')
        payload['lines'] = _lines(payload.get('lines'))
        payload['extras'] = _extras(payload.get('extras', []))
        super().__init__(payload, target=target)

    def _execute(self, ctx):
        conn = ctx.conn
        loc_id = self.target
        reason = operations._reason(ctx, self.payload['reason'])
        lines, extras = self.payload['lines'], self.payload['extras']
        location = _location(conn, loc_id)
        blocked = _blocked_reason(location)
        if blocked:
            _fail('audit_not_auditable', blocked)
        expected = _expected_items(conn, loc_id)
        submitted = [line['item_id'] for line in lines]
        expected_ids = {item['id'] for item in expected}
        if len(submitted) != len(set(submitted)):
            _fail('audit_invalid', '清单里有重复的物品')
        if set(submitted) != expected_ids:
            _fail('audit_stale', '位置里的物品已经变化，请按最新清单重新确认', expected=sorted(expected_ids))
        by_id = {item['id']: item for item in expected}
        stamp = now()
        operation_id = ctx._operation_id
        public_lines, public_extras = [], []
        present_count = missing_count = extra_created = extra_pending = 0
        closed_ids = []
        for line in lines:
            item = by_id[line['item_id']]
            usage = line.get('usage')
            usage_before = item.get('usage_frequency')
            usage_changed = usage is not None and usage != usage_before
            history_id = None
            if usage_changed:
                updated, history_id = apply_item_changes(
                    ctx, item, {'usage_frequency': usage}, reason=reason)
                item['version'] = updated['version']
                item['usage_frequency'] = usage
            if line['result'] == 'present':
                closed_ids.extend(_close_item_here(conn, loc_id, item['id'], operation_id))
                _insert_line(conn, operation_id, loc_id, 'present', item['name'], 'closed', stamp,
                             item_id=item['id'], note=line['note'],
                             usage_before=usage_before if usage_changed else None,
                             usage_after=usage if usage_changed else None)
                present_count += 1
            else:
                _insert_line(conn, operation_id, loc_id, 'missing', item['name'], 'open', stamp,
                             item_id=item['id'], note=line['note'],
                             usage_before=usage_before if usage_changed else None,
                             usage_after=usage if usage_changed else None)
                missing_count += 1
            public_lines.append({'item_id': item['id'], 'name': item['name'], 'result': line['result'],
                                 'note': line['note'], 'usage': usage,
                                 'usage_label': usage_label(usage),
                                 'usage_changed': usage_changed, 'history_id': history_id})
        open_missing = conn.execute(
            '''SELECT id, item_id FROM location_audit_lines
               WHERE location_id=? AND kind='missing' AND status='open' ''', (loc_id,)).fetchall()
        stale_ids = [row['id'] for row in open_missing if row['item_id'] not in expected_ids]
        for stale_id in stale_ids:
            conn.execute(
                "UPDATE location_audit_lines SET status='closed', resolved_by=? WHERE id=?",
                (operation_id, stale_id))
        closed_ids.extend(stale_ids)
        for index, extra in enumerate(extras):
            observation_id = extra['observation_id'] or _child_id(operation_id, f'pending:{index}')
            open_row = conn.execute(
                '''SELECT * FROM location_audit_lines
                   WHERE location_id=? AND observation_id=? AND kind='extra_pending' AND status='open' ''',
                (loc_id, observation_id)).fetchone()
            if extra['observation_id'] and not open_row and conn.execute(
                    '''SELECT 1 FROM location_audit_lines
                       WHERE location_id=? AND observation_id=? AND status!='void' ''',
                    (loc_id, observation_id)).fetchone():
                _fail('audit_observation_used', '该多出物品已经处理过', observation_id=observation_id)
            name = extra['name'] or (open_row['name'] if open_row else '')
            if not name:
                _fail('audit_invalid', '请填写多出来的物品名称')
            note = extra['note'] if extra['note'] or not open_row else open_row['note']
            if open_row and not extra['photos']:
                _fail('audit_invalid', '待拍照的多出物品需要照片后才能入库', observation_id=observation_id)
            if extra['photos']:
                item_id = _child_id(operation_id, 'item:' + observation_id)
                created = insert_item(ctx, item_id, {
                    'id': item_id, 'name': name, 'location_id': loc_id, 'quantity': None,
                    'precision': 'unknown', 'unit': '件', 'category': '', 'model': '',
                    'condition': 'untested', 'identity': 'pending', 'notes': note,
                    'photos': extra['photos']}, reason=reason)
                if open_row:
                    closed_ids.extend(_close_line(conn, open_row['id'], operation_id))
                _insert_line(conn, operation_id, loc_id, 'extra_item', name, 'closed', stamp,
                             item_id=created['id'], observation_id=observation_id, note=note)
                extra_created += 1
                public_extras.append({'name': name, 'note': note, 'observation_id': observation_id,
                                      'item_id': created['id'], 'intake': 'created'})
            else:
                _insert_line(conn, operation_id, loc_id, 'extra_pending', name, 'open', stamp,
                             observation_id=observation_id, note=note)
                extra_pending += 1
                public_extras.append({'name': name, 'note': note, 'observation_id': observation_id,
                                      'item_id': None, 'intake': 'pending_photo'})
        changes = _change_counts(conn, stamp).get(loc_id, 0)
        interval = _interval_for(changes)
        conn.execute('''INSERT INTO location_audits
            (id,location_id,status,reason,interval_days,completed_at,present_count,missing_count,
             extra_created_count,extra_pending_count) VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (operation_id, loc_id, 'completed', reason, interval, stamp, present_count,
             missing_count, extra_created, extra_pending))
        result = {'id': operation_id, 'location_id': loc_id, 'status': 'completed', 'reason': reason,
                  'interval_days': interval, 'change_count': changes,
                  'completed_at': stamp, 'next_due_at': _due_at(stamp, interval),
                  'counts': {'present': present_count, 'missing': missing_count,
                             'extra_created': extra_created, 'extra_pending': extra_pending,
                             'findings_closed': len(closed_ids)},
                  'lines': public_lines, 'extras': public_extras,
                  'idle_candidates': _idle_candidates(conn, loc_id, stamp),
                  'closed_finding_ids': closed_ids, 'stale_finding_ids': stale_ids,
                  'warnings': [{'code': 'location_archived',
                                'message': '该位置已归档。巡检仍记在这个位置上，不会因此删除或恢复归档。'}]
                  if location['archived'] else []}
        return operations.Result(result, status=201)


class RevertLocationAudit(Command):
    uuid_target = True
    fields = REVERT_FIELDS | {'audit_id', 'location_id'}
    kind = 'location_audit.revert'
    conflict = '该撤销编号已用于其他内容'

    def __init__(self, payload, *, location_id, target=None):
        payload = _body(payload, REVERT_FIELDS | {'audit_id'})
        payload['reason'] = _reason_text(payload, '请填写撤销原因')
        payload['audit_id'] = identifier(payload.get('audit_id'))
        # location_id is part of the receipt digest. The same operation_id against
        # another location conflicts instead of returning the stored receipt.
        payload['location_id'] = identifier(location_id)
        super().__init__(payload, target=payload['audit_id'])
        self.location_id = payload['location_id']

    def _execute(self, ctx):
        conn = ctx.conn
        audit_id = self.payload['audit_id']
        reason = operations._reason(ctx, self.payload['reason'])
        _location(conn, self.location_id)
        audit = conn.execute('SELECT * FROM location_audits WHERE id=? AND location_id=?',
                             (audit_id, self.location_id)).fetchone()
        if not audit:
            raise DomainError('not_found', NOT_FOUND_MESSAGE)
        if audit['status'] != 'completed':
            _fail('audit_not_latest', '这次巡检已经撤销')
        latest = conn.execute(
            '''SELECT id FROM location_audits WHERE location_id=? AND status='completed'
               ORDER BY completed_at DESC, id DESC LIMIT 1''', (self.location_id,)).fetchone()
        if latest['id'] != audit_id:
            _fail('audit_not_latest', '只能撤销该位置最近一次未撤销的巡检')
        created = conn.execute(
            '''SELECT item_id FROM location_audit_lines
               WHERE audit_id=? AND kind='extra_item' AND item_id IS NOT NULL ORDER BY id''',
            (audit_id,)).fetchall()
        for row in created:
            item = conn.execute('SELECT version, condition FROM items WHERE id=?', (row['item_id'],)).fetchone()
            if not item or item['version'] != 1 or item['condition'] == 'disposed':
                _fail('audit_revert_conflict', '巡检新建的物品已被修改，请先处理后再撤销这次巡检',
                      item_id=row['item_id'])
        usage_rows = conn.execute(
            '''SELECT item_id, usage_before, usage_after FROM location_audit_lines
               WHERE audit_id=? AND usage_after IS NOT NULL ORDER BY id''', (audit_id,)).fetchall()
        for row in usage_rows:
            item = conn.execute('SELECT usage_frequency FROM items WHERE id=?', (row['item_id'],)).fetchone()
            if not item or item['usage_frequency'] != row['usage_after']:
                _fail('audit_revert_conflict', '这次记下的使用频率已被修改，请先处理后再撤销这次巡检',
                      item_id=row['item_id'])
        reopened_rows = conn.execute(
            '''SELECT id FROM location_audit_lines WHERE resolved_by=? AND audit_id<>? AND status='closed' ''',
            (audit_id, audit_id)).fetchall()
        disposed = []
        for row in created:
            clear_item_intents(conn, row['item_id'])
            current = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (row['item_id'],)).fetchone())
            apply_item_changes(ctx, current, {'condition': 'disposed'}, reason=reason)
            disposed.append(row['item_id'])
        restored_usage = []
        for row in usage_rows:
            current = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (row['item_id'],)).fetchone())
            apply_item_changes(ctx, current, {'usage_frequency': row['usage_before']}, reason=reason)
            restored_usage.append(row['item_id'])
        if reopened_rows:
            conn.execute(
                '''UPDATE location_audit_lines SET status='open', resolved_by=NULL
                   WHERE resolved_by=? AND audit_id<>? AND status='closed' ''', (audit_id, audit_id))
        conn.execute("UPDATE location_audit_lines SET status='void' WHERE audit_id=?", (audit_id,))
        stamp = now()
        conn.execute('UPDATE location_audits SET status=?, reverted_at=? WHERE id=?',
                     ('reverted', stamp, audit_id))
        return {'id': ctx._operation_id, 'audit_id': audit_id, 'location_id': self.location_id,
                'reverted': True, 'reason': reason, 'disposed_item_ids': disposed,
                'restored_usage_item_ids': restored_usage,
                'reopened_finding_ids': [row['id'] for row in reopened_rows]}


class PlaceFoundItem(Command):
    fields = PLACE_FIELDS | {'finding_id'}
    kind = 'location_audit.place'
    conflict = '该归位编号已用于其他内容'

    def __init__(self, payload, *, target=None):
        payload = _body(payload, self.fields)
        payload['reason'] = _reason_text(payload, '请填写归位原因')
        payload['location_id'] = identifier(payload.get('location_id'))
        finding_id = payload.get('finding_id')
        if type(finding_id) is not int or finding_id < 1:
            _fail('audit_invalid', '待查编号无效')
        super().__init__(payload, target=str(finding_id))

    def _execute(self, ctx):
        conn = ctx.conn
        reason = operations._reason(ctx, self.payload['reason'])
        finding_id = self.payload['finding_id']
        target_id = self.payload['location_id']
        row = conn.execute('SELECT * FROM location_audit_lines WHERE id=?', (finding_id,)).fetchone()
        if not row or row['kind'] != 'missing':
            raise DomainError('not_found', NOT_FOUND_MESSAGE)
        if row['status'] != 'open':
            _fail('audit_finding_closed', '这条待查已经关闭')
        target = _location(conn, target_id)
        if _system_of(target) == 'unlocated':
            _fail('audit_not_auditable', '未定位不是归位处。请选一个能放东西的位置。')
        item_row = conn.execute('SELECT * FROM items WHERE id=?', (row['item_id'],)).fetchone()
        if not item_row:
            _fail('audit_place_conflict', '待查的物品已不在库中')
        item = item_dict(item_row)
        if item['condition'] == 'disposed':
            _fail('audit_place_conflict', '这件已经处理。请先确认是否恢复；系统不会自动改状态。')
        warnings = []
        if target['archived']:
            warnings.append({'code': 'location_archived', 'message': '归位到了已归档的位置。这次不会取消归档。'})
        if _system_of(target) == 'carry':
            warnings.append({'code': 'placed_carry', 'message': '已归到随身 / 在用。这个位置不参与在位巡检。'})
        moved = item['location_id'] != target_id
        closed_ids = _close_item_anywhere(conn, item['id'], ctx._operation_id)
        version = item['version']
        history_id = None
        if moved:
            updated, history_id = apply_item_changes(ctx, item, {'location_id': target_id}, reason=reason)
            version = updated['version']
        result = {
            'id': ctx._operation_id, 'finding_id': finding_id, 'item_id': item['id'],
            'name': item['name'], 'from_location_id': item['location_id'],
            'location_id': target_id, 'moved': moved, 'version': version,
            'closed_finding_ids': closed_ids, 'reason': reason, 'warnings': warnings}
        if history_id is not None:
            result['history_id'] = history_id
        return operations.Result(result, status=201)


class DecideIdleCandidate(Command):
    uuid_target = True
    fields = IDLE_FIELDS
    kind = 'location_audit.idle'
    conflict = '该处理编号已用于其他内容'

    def __init__(self, payload, *, target=None):
        payload = _body(payload, self.fields)
        payload['reason'] = _reason_text(payload, '请填写处理原因')
        payload['item_id'] = identifier(payload.get('item_id'))
        payload['location_id'] = identifier(payload.get('location_id'))
        if payload.get('action') not in IDLE_ACTIONS:
            _fail('audit_invalid', '处置只能是保留、送人、卖掉或丢弃')
        super().__init__(payload, target=payload['item_id'])

    def _execute(self, ctx):
        conn = ctx.conn
        reason = operations._reason(ctx, self.payload['reason'])
        action = self.payload['action']
        item_id = self.payload['item_id']
        loc_id = self.payload['location_id']
        location = _location(conn, loc_id)
        blocked = _blocked_reason(location)
        if blocked:
            _fail('audit_not_auditable', blocked)
        row = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if not row:
            raise DomainError('not_found', NOT_FOUND_MESSAGE)
        item = item_dict(row)
        stamp = now()
        if item['condition'] == 'disposed':
            _fail('idle_already_settled', '这件已经处理。要改去向请先撤销那次处理；系统不会自动再写一次。')
        if item['location_id'] != loc_id or _idle_of(
                item, stamp, _open_missing_ids(conn, loc_id), _project_busy_ids(conn)) is None:
            _fail('idle_not_candidate', '这件现在不是这个位置的闲置候选。')
        if action == 'keep':
            notes = _note_with(item['notes'], KEEP_PREFIX, f'复盘：{stamp[:10]} 保留')
            condition = item['condition']
        else:
            notes = _note_with(item['notes'], DISPOSE_PREFIX, f'处置：{IDLE_ACTIONS[action]}')
            condition = 'disposed'
        if notes == (item.get('notes') or '') and condition == item['condition']:
            return operations.Result({
                'id': ctx._operation_id, 'item_id': item_id, 'name': item['name'],
                'location_id': loc_id, 'action': action, 'action_label': IDLE_ACTIONS[action],
                'condition': condition, 'notes': notes, 'version': item['version'],
                'history_id': None, 'reason': reason}, status=201)
        updated, history_id = apply_item_changes(
            ctx, item, {'notes': notes, 'condition': condition}, reason=reason)
        return operations.Result({
            'id': ctx._operation_id, 'item_id': item_id, 'name': item['name'],
            'location_id': loc_id, 'action': action, 'action_label': IDLE_ACTIONS[action],
            'condition': updated['condition'], 'notes': updated['notes'],
            'version': updated['version'], 'history_id': history_id, 'reason': reason}, status=201)
