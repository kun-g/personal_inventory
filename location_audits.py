"""One location inspection at a time: checklist in, findings and optional new items out.

Callers do not pass a version or an interval. The write compares the submitted item
ids with the rows still expected at this location, and a mismatch returns the current
ids. Missing items stay in place; "待查" is an open finding, not a condition or a deletion.
An extra becomes an item only when it already has a user photo.
A line may also record usage frequency. That is one item column, written through the
same item transaction when the value changes. Idle candidates are listed after the
audit; disposing one is a later, confirmed write. There is no last-used timestamp.

Receipts follow ADR-0002: kind is ``location_audit.*``, and the v2 hash covers only
the declared command fields (not ``operation_id``). PR #22's ``inventory.operations.apply``
is not on this branch, so these routes still commit through ``operation_receipts.replay``.
Move the writes onto ``apply`` when that pipeline reaches main; do not grow a second one.
"""
import hashlib
import json
import uuid
from datetime import datetime, timedelta

from flask import abort, jsonify

from locations import SYSTEM_TYPES
from operation_receipts import replay

LINE_FIELDS = {'item_id', 'result', 'note', 'usage'}
EXTRA_FIELDS = {'name', 'note', 'photos', 'observation_id'}
RECORD_FIELDS = {'operation_id', 'reason', 'lines', 'extras'}
REVERT_FIELDS = {'operation_id', 'reason'}
PLACE_FIELDS = {'operation_id', 'reason', 'location_id'}
IDLE_FIELDS = {'operation_id', 'reason', 'item_id', 'location_id', 'action'}
USAGE_LABELS = {'often': '常用', 'sometimes': '偶尔', 'rare': '很少', 'unused': '没用过'}
USAGE_CODES = {code: code for code in USAGE_LABELS}
USAGE_CODES.update({label: code for code, label in USAGE_LABELS.items()})
IDLE_ACTIONS = {'keep': '保留', 'give': '送人', 'sell': '卖掉', 'discard': '丢弃'}
DISPOSE_ACTIONS = {'give', 'sell', 'discard'}
IDLE_MIN_DAYS = 90
KEEP_PREFIX = '复盘：'
DISPOSE_PREFIX = '处置：'
EXCLUDED_CONDITIONS = ('disposed', 'incoming')
DEFAULT_INTERVAL_DAYS = 90
FREQUENT_INTERVAL_DAYS = 30
FREQUENT_CHANGE_THRESHOLD = 5
FREQUENT_WINDOW_DAYS = 30
CONFIRM_AFTER_DAYS = 180
CONFIRM_HINT = '已超过 180 天仍未找到。请确认是否处理；不会自动改状态。'
KIND_RECORD = 'location_audit.record'
KIND_REVERT = 'location_audit.revert'
KIND_PLACE = 'location_audit.place'
KIND_IDLE = 'location_audit.idle'
RULE = {'default_days': DEFAULT_INTERVAL_DAYS, 'frequent_days': FREQUENT_INTERVAL_DAYS,
        'frequent_threshold': FREQUENT_CHANGE_THRESHOLD, 'window_days': FREQUENT_WINDOW_DAYS,
        'confirm_after_days': CONFIRM_AFTER_DAYS, 'idle_min_days': IDLE_MIN_DAYS}


def usage_code(value):
    """Stored frequency code. None means the caller did not record one."""
    if value is None:
        return None
    if not isinstance(value, str) or value not in USAGE_CODES:
        raise ValueError('使用频率无效')
    return USAGE_CODES[value]


def usage_label(code):
    return USAGE_LABELS.get(code)


def note_with(notes, prefix, line):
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


def digest_of(canonical):
    """ADR-0002 v2 receipt hash: declared fields only, same encoding as the write pipeline."""
    return 'v2:' + hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()


def install(app, transaction_item, validate_item, item_dict, body, now):
    def fail(status, code, message, **details):
        response = jsonify(error=message, code=code, **details)
        response.status_code = status
        abort(response)

    def child_id(operation_id, name):
        return str(uuid.uuid5(uuid.UUID(operation_id), name))

    def due_at(completed_at, interval_days):
        return (datetime.fromisoformat(completed_at) + timedelta(days=interval_days)).isoformat()

    def change_counts(conn, stamp):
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

    def interval_for(change_count):
        if change_count >= FREQUENT_CHANGE_THRESHOLD:
            return FREQUENT_INTERVAL_DAYS
        return DEFAULT_INTERVAL_DAYS

    def due_state(last, interval, stamp):
        if last is None:
            return True, 'never', None
        next_due = due_at(last['completed_at'], interval)
        due = datetime.fromisoformat(next_due) <= datetime.fromisoformat(stamp)
        return due, ('overdue' if due else 'scheduled'), next_due

    def latest_completed(conn, loc_id):
        return conn.execute(
            '''SELECT * FROM location_audits WHERE location_id=? AND status='completed'
               ORDER BY completed_at DESC, id DESC LIMIT 1''', (loc_id,)).fetchone()

    def system_of(location):
        return location.get('system_type') or SYSTEM_TYPES.get(location['id'])

    with app.app_context():
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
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
            item_columns = {row['name'] for row in conn.execute('PRAGMA table_info(items)')}
            if 'usage_frequency' not in item_columns:
                conn.execute('ALTER TABLE items ADD COLUMN usage_frequency TEXT')
            line_columns = {row['name'] for row in conn.execute('PRAGMA table_info(location_audit_lines)')}
            for name in ('usage_before', 'usage_after'):
                if name not in line_columns:
                    conn.execute(f'ALTER TABLE location_audit_lines ADD COLUMN {name} TEXT')

    def location_row(conn, loc_id):
        row = conn.execute('SELECT * FROM locations WHERE id=?', (loc_id,)).fetchone()
        if not row:
            abort(404)
        return dict(row)

    def blocked_reason(location):
        system = location.get('system_type') or SYSTEM_TYPES.get(location['id'])
        if system == 'unlocated':
            return '未定位不是一个能走过去的地方。先把物品归到具体位置，再按位置巡检。'
        if system == 'carry':
            return '随身 / 在用没有固定存放点，不做在位巡检。'
        return None

    def expected_items(conn, loc_id):
        rows = conn.execute(
            f'''SELECT * FROM items WHERE location_id=? AND condition NOT IN ({",".join("?" * len(EXCLUDED_CONDITIONS))})
                ORDER BY created_at, id''', (loc_id, *EXCLUDED_CONDITIONS)).fetchall()
        return [item_dict(row) for row in rows]

    def lineage(conn, location):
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

    def counts_of(audit):
        return {'present': audit['present_count'], 'missing': audit['missing_count'],
                'extra_created': audit['extra_created_count'], 'extra_pending': audit['extra_pending_count']}

    def audit_brief(audit):
        return {'id': audit['id'], 'status': audit['status'], 'reason': audit['reason'],
                'interval_days': audit['interval_days'], 'completed_at': audit['completed_at'],
                'reverted_at': audit['reverted_at'],
                'next_due_at': due_at(audit['completed_at'], audit['interval_days']),
                'counts': counts_of(audit)}

    def insert_line(conn, audit_id, loc_id, kind, name, status, stamp, item_id=None,
                    observation_id=None, note='', resolved_by=None, usage_before=None, usage_after=None):
        return conn.execute('''INSERT INTO location_audit_lines
            (audit_id,location_id,kind,item_id,observation_id,name,note,status,resolved_by,created_at,
             usage_before,usage_after)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
            (audit_id, loc_id, kind, item_id, observation_id, name, note, status, resolved_by, stamp,
             usage_before, usage_after)).lastrowid

    def close_open(conn, where, params, resolved_by):
        rows = conn.execute(f'SELECT id FROM location_audit_lines WHERE {where}', params).fetchall()
        if rows:
            conn.execute(f"UPDATE location_audit_lines SET status='closed', resolved_by=? WHERE {where}",
                         (resolved_by, *params))
        return [row['id'] for row in rows]

    def missing_finding(conn, row, stamp, *, with_place=False):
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
                        path=lineage(conn, dict(location)) if location else [],
                        current_location_name=current_name['name'] if current_name else None)
        return body

    def held_days(created_at, stamp):
        return (datetime.fromisoformat(stamp) - datetime.fromisoformat(created_at)).days

    def open_missing_ids(conn, loc_id):
        rows = conn.execute(
            '''SELECT item_id FROM location_audit_lines
               WHERE location_id=? AND kind='missing' AND status='open' ''', (loc_id,)).fetchall()
        return {row['item_id'] for row in rows}

    def idle_of(item, stamp, missing_ids):
        """Present, rarely used, and already in inventory for one default cycle."""
        if item['id'] in missing_ids or item['condition'] in EXCLUDED_CONDITIONS:
            return None
        usage = item.get('usage_frequency')
        if usage not in ('rare', 'unused'):
            return None
        days = held_days(item['created_at'], stamp)
        if days < IDLE_MIN_DAYS:
            return None
        return {'item_id': item['id'], 'name': item['name'], 'usage': usage,
                'usage_label': usage_label(usage), 'held_days': days, 'created_at': item['created_at'],
                'actions': [{'action': action, 'label': label} for action, label in IDLE_ACTIONS.items()]}

    def idle_candidates(conn, loc_id, stamp):
        missing_ids = open_missing_ids(conn, loc_id)
        return [row for item in expected_items(conn, loc_id)
                if (row := idle_of(item, stamp, missing_ids))]

    def item_payload(item, operation_id, reason, **changes):
        from app import text
        payload = {'id': item['id'], 'operation_id': operation_id, 'version': item['version'],
                   'reason': text(reason, 250), 'name': item['name'], 'location_id': item['location_id'],
                   'quantity': item['quantity'], 'precision': item['precision'], 'unit': item['unit'],
                   'category': item['category'], 'model': item['model'], 'condition': item['condition'],
                   'identity': item['identity'], 'notes': item['notes'], 'photos': item['photos'],
                   'usage_frequency': item.get('usage_frequency')}
        payload.update(changes)
        return payload

    def write_item(conn, item, operation_id, reason, **changes):
        payload = item_payload(item, operation_id, reason, **changes)
        updated = transaction_item(conn, payload, validate_item(payload), True, manage_transaction=False)
        history_id = conn.execute(
            'SELECT id FROM history WHERE item_id=? ORDER BY id DESC LIMIT 1', (item['id'],)).fetchone()['id']
        return updated, history_id

    @app.get('/api/locations/<loc_id>/audit')
    def location_audit_plan(loc_id):
        from app import identifier
        loc_id = identifier(loc_id)
        conn = app.db()
        location = location_row(conn, loc_id)
        reason = blocked_reason(location)
        expected = [] if reason else expected_items(conn, loc_id)
        stamp = now()
        open_rows = conn.execute(
            '''SELECT * FROM location_audit_lines WHERE location_id=? AND status='open' ORDER BY id''',
            (loc_id,)).fetchall()
        findings = []
        for row in open_rows:
            if row['kind'] == 'missing':
                findings.append(missing_finding(conn, row, stamp))
            elif row['kind'] == 'extra_pending':
                findings.append({'kind': 'extra_pending', 'observation_id': row['observation_id'],
                                 'name': row['name'], 'note': row['note'], 'audit_id': row['audit_id']})
        children = []
        for child in conn.execute('SELECT * FROM locations WHERE parent_id=? ORDER BY code, name', (loc_id,)):
            child_count = conn.execute(
                f'''SELECT COUNT(*) FROM items WHERE location_id=? AND condition NOT IN ({",".join("?" * len(EXCLUDED_CONDITIONS))})''',
                (child['id'], *EXCLUDED_CONDITIONS)).fetchone()[0]
            children.append({'id': child['id'], 'name': child['name'], 'code': child['code'],
                             'archived': bool(child['archived']), 'auditable_count': child_count})
        audits = [dict(row) for row in conn.execute(
            'SELECT * FROM location_audits WHERE location_id=? ORDER BY completed_at DESC, id DESC', (loc_id,))]
        last = next((row for row in audits if row['status'] == 'completed'), None)
        if reason:
            due, due_reason, next_due = False, 'not_auditable', None
            interval, changes = None, 0
        else:
            changes = change_counts(conn, stamp).get(loc_id, 0)
            interval = interval_for(changes)
            due, due_reason, next_due = due_state(last, interval, stamp)
        warnings = []
        if location['archived'] and not reason:
            warnings.append({'code': 'location_archived', 'message': '该位置已归档。巡检仍记在这个位置上，不会因此删除或恢复归档。'})
        by_item = {row['item_id'] for row in open_rows if row['kind'] == 'missing'}
        return jsonify(location_id=loc_id, name=location['name'], code=location['code'],
                       path=lineage(conn, location), archived=bool(location['archived']),
                       system_type=location.get('system_type'), auditable=reason is None,
                       blocked_reason=reason, warnings=warnings, scope='direct',
                       qr_query='location=' + loc_id, resident_count=len(expected) if not reason else conn.execute(
                           f'''SELECT COUNT(*) FROM items WHERE location_id=? AND condition NOT IN ({",".join("?" * len(EXCLUDED_CONDITIONS))})''',
                           (loc_id, *EXCLUDED_CONDITIONS)).fetchone()[0],
                       expected=[{'item_id': item['id'], 'name': item['name'], 'model': item['model'],
                                  'category': item['category'], 'quantity': item['quantity'],
                                  'precision': item['precision'], 'unit': item['unit'],
                                  'identity': item['identity'], 'condition': item['condition'],
                                  'photo_count': len(item['photos']),
                                  'usage': item.get('usage_frequency'),
                                  'usage_label': usage_label(item.get('usage_frequency')),
                                  'open_missing': item['id'] in by_item} for item in expected],
                       open_findings=findings, children=children,
                       idle_candidates=[] if reason else idle_candidates(conn, loc_id, stamp),
                       last_audit=audit_brief(last) if last else None, due=due, due_reason=due_reason,
                       interval_days=interval, change_count=changes, next_due_at=next_due,
                       recent=[audit_brief(row) for row in audits[:8]])

    def line_shapes(raw):
        from app import identifier, text
        parsed = []
        for row in raw:
            if not isinstance(row, dict) or set(row) - LINE_FIELDS:
                fail(400, 'audit_invalid', '清单里有无法识别的字段')
            result = row.get('result')
            if result not in ('present', 'missing'):
                fail(400, 'audit_invalid', '每件物品只能标为在或不在')
            if 'usage' in row and row.get('usage') is not None:
                try:
                    usage = usage_code(row.get('usage'))
                except ValueError:
                    fail(400, 'audit_invalid', '使用频率只能是常用、偶尔、很少、没用过，也可以不填')
            else:
                usage = None
            parsed.append({'item_id': identifier(row.get('item_id')), 'result': result,
                           'note': text(row.get('note', ''), 500), 'usage': usage})
        return parsed

    def extra_shapes(raw):
        from app import identifier, text
        parsed, seen = [], set()
        for row in raw:
            if not isinstance(row, dict) or set(row) - EXTRA_FIELDS:
                fail(400, 'audit_invalid', '多出来的物品含无法识别的字段')
            photos = row.get('photos', [])
            if not isinstance(photos, list):
                fail(400, 'audit_invalid', '多出来的物品照片需为列表')
            observation_id = row.get('observation_id') or None
            if observation_id:
                observation_id = identifier(observation_id)
                if observation_id in seen:
                    fail(400, 'audit_invalid', '同一次巡检里多出物品的编号重复')
                seen.add(observation_id)
            name = text(row.get('name', ''), 150)
            parsed.append({'name': name, 'note': text(row.get('note', ''), 500),
                           'photos': photos, 'observation_id': observation_id})
        return parsed

    def create_extra(conn, loc_id, operation_id, observation_id, name, note, photos, reason):
        from app import text
        item_id = child_id(operation_id, 'item:' + observation_id)
        payload = {'id': item_id, 'operation_id': child_id(operation_id, 'create:' + observation_id),
                   'name': name, 'location_id': loc_id, 'quantity': None, 'precision': 'unknown',
                   'unit': '件', 'category': '', 'model': '', 'condition': 'untested',
                   'identity': 'pending', 'notes': note, 'photos': photos, 'reason': text(reason, 250)}
        return transaction_item(conn, payload, validate_item(payload), creation_reason=reason,
                                manage_transaction=False)

    @app.post('/api/locations/<loc_id>/audits')
    def record_location_audit(loc_id):
        from app import identifier, text
        loc_id = identifier(loc_id)
        payload = body()
        if set(payload) - RECORD_FIELDS:
            fail(400, 'audit_invalid', '请求里有无法识别的字段')
        operation_id = identifier(payload.get('operation_id'))
        reason = text(payload.get('reason', ''), 250)
        if not reason:
            fail(400, 'audit_invalid', '请填写巡检原因')
        if not isinstance(payload.get('lines'), list):
            fail(400, 'audit_invalid', '请提交本次应有物品的在位清单')
        extras_raw = payload.get('extras', [])
        if not isinstance(extras_raw, list):
            fail(400, 'audit_invalid', '多出来的物品需为列表')
        lines = line_shapes(payload['lines'])
        extras = extra_shapes(extras_raw)
        canonical_lines = [{key: line[key] for key in ('item_id', 'result', 'note')} |
                           ({'usage': line['usage']} if line['usage'] else {}) for line in lines]
        digest = digest_of({'reason': reason, 'lines': canonical_lines, 'extras': extras})
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, KIND_RECORD, loc_id, digest,
                              conflict='该巡检编号已用于其他内容')
            if previous is not None:
                return jsonify(previous)
            location = location_row(conn, loc_id)
            blocked = blocked_reason(location)
            if blocked:
                fail(400, 'audit_not_auditable', blocked)
            expected = expected_items(conn, loc_id)
            submitted = [line['item_id'] for line in lines]
            expected_ids = {item['id'] for item in expected}
            if len(submitted) != len(set(submitted)):
                fail(400, 'audit_invalid', '清单里有重复的物品')
            if set(submitted) != expected_ids:
                fail(409, 'audit_stale', '位置里的物品已经变化，请按最新清单重新确认',
                     expected=sorted(expected_ids))
            by_id = {item['id']: item for item in expected}
            stamp = now()
            public_lines, public_extras = [], []
            present_count = missing_count = extra_created = extra_pending = 0
            closed_ids = []
            for line in lines:
                item = by_id[line['item_id']]
                usage_before = item.get('usage_frequency')
                usage_changed = line['usage'] is not None and line['usage'] != usage_before
                history_id = None
                if usage_changed:
                    updated, history_id = write_item(
                        conn, item, child_id(operation_id, 'usage:' + item['id']), reason,
                        usage_frequency=line['usage'])
                    item['version'] = updated['version']
                    item['usage_frequency'] = line['usage']
                if line['result'] == 'present':
                    closed_ids.extend(close_open(
                        conn, "location_id=? AND item_id=? AND kind='missing' AND status='open'",
                        (loc_id, item['id']), operation_id))
                    insert_line(conn, operation_id, loc_id, 'present', item['name'], 'closed', stamp,
                                item_id=item['id'], note=line['note'],
                                usage_before=usage_before if usage_changed else None,
                                usage_after=line['usage'] if usage_changed else None)
                    present_count += 1
                else:
                    insert_line(conn, operation_id, loc_id, 'missing', item['name'], 'open', stamp,
                                item_id=item['id'], note=line['note'],
                                usage_before=usage_before if usage_changed else None,
                                usage_after=line['usage'] if usage_changed else None)
                    missing_count += 1
                public_lines.append({'item_id': item['id'], 'name': item['name'], 'result': line['result'],
                                     'note': line['note'], 'usage': line['usage'],
                                     'usage_label': usage_label(line['usage']),
                                     'usage_changed': usage_changed, 'history_id': history_id})
            open_missing = conn.execute(
                '''SELECT id, item_id FROM location_audit_lines
                   WHERE location_id=? AND kind='missing' AND status='open' ''', (loc_id,)).fetchall()
            stale_ids = [row['id'] for row in open_missing if row['item_id'] not in expected_ids]
            if stale_ids:
                conn.execute(
                    f"""UPDATE location_audit_lines SET status='closed', resolved_by=?
                        WHERE id IN ({','.join('?' * len(stale_ids))})""", (operation_id, *stale_ids))
                closed_ids.extend(stale_ids)
            for index, extra in enumerate(extras):
                observation_id = extra['observation_id'] or child_id(operation_id, f'pending:{index}')
                open_row = conn.execute(
                    '''SELECT * FROM location_audit_lines
                       WHERE location_id=? AND observation_id=? AND kind='extra_pending' AND status='open' ''',
                    (loc_id, observation_id)).fetchone()
                if extra['observation_id'] and not open_row and conn.execute(
                        '''SELECT 1 FROM location_audit_lines
                           WHERE location_id=? AND observation_id=? AND status!='void' ''',
                        (loc_id, observation_id)).fetchone():
                    fail(409, 'audit_observation_used', '该多出物品已经处理过', observation_id=observation_id)
                name = extra['name'] or (open_row['name'] if open_row else '')
                if not name:
                    fail(400, 'audit_invalid', '请填写多出来的物品名称')
                note = extra['note'] if extra['note'] or not open_row else open_row['note']
                if open_row and not extra['photos']:
                    fail(400, 'audit_invalid', '待拍照的多出物品需要照片后才能入库', observation_id=observation_id)
                if extra['photos']:
                    created = create_extra(conn, loc_id, operation_id, observation_id, name, note,
                                           extra['photos'], reason)
                    if open_row:
                        closed_ids.extend(close_open(conn, 'id=?', (open_row['id'],), operation_id))
                    insert_line(conn, operation_id, loc_id, 'extra_item', name, 'closed', stamp,
                                item_id=created['id'], observation_id=observation_id, note=note)
                    extra_created += 1
                    public_extras.append({'name': name, 'note': note, 'observation_id': observation_id,
                                          'item_id': created['id'], 'intake': 'created'})
                else:
                    insert_line(conn, operation_id, loc_id, 'extra_pending', name, 'open', stamp,
                                observation_id=observation_id, note=note)
                    extra_pending += 1
                    public_extras.append({'name': name, 'note': note, 'observation_id': observation_id,
                                          'item_id': None, 'intake': 'pending_photo'})
            changes = change_counts(conn, stamp).get(loc_id, 0)
            interval = interval_for(changes)
            conn.execute('''INSERT INTO location_audits
                (id,location_id,status,reason,interval_days,completed_at,present_count,missing_count,
                 extra_created_count,extra_pending_count) VALUES(?,?,?,?,?,?,?,?,?,?)''',
                (operation_id, loc_id, 'completed', reason, interval, stamp, present_count,
                 missing_count, extra_created, extra_pending))
            result = {'id': operation_id, 'location_id': loc_id, 'status': 'completed', 'reason': reason,
                      'interval_days': interval, 'change_count': changes,
                      'completed_at': stamp, 'next_due_at': due_at(stamp, interval),
                      'counts': {'present': present_count, 'missing': missing_count,
                                 'extra_created': extra_created, 'extra_pending': extra_pending,
                                 'findings_closed': len(closed_ids)},
                      'lines': public_lines, 'extras': public_extras,
                      'idle_candidates': idle_candidates(conn, loc_id, stamp),
                      'closed_finding_ids': closed_ids, 'stale_finding_ids': stale_ids,
                      'warnings': [{'code': 'location_archived',
                                    'message': '该位置已归档。巡检仍记在这个位置上，不会因此删除或恢复归档。'}]
                      if location['archived'] else []}
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, KIND_RECORD, loc_id, digest, json.dumps(result), stamp))
        return jsonify(result), 201

    def dispose_created(conn, item_id, operation_id, reason):
        from app import text
        row = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if not row:
            fail(409, 'audit_revert_conflict', '巡检新建的物品已不在库中', item_id=item_id)
        item = item_dict(row)
        if item['version'] != 1 or item['condition'] == 'disposed':
            fail(409, 'audit_revert_conflict', '巡检新建的物品已被修改，请先处理后再撤销这次巡检', item_id=item_id)
        payload = {'id': item['id'], 'operation_id': operation_id, 'version': item['version'],
                   'reason': text(reason, 250), 'name': item['name'], 'location_id': item['location_id'],
                   'quantity': item['quantity'], 'precision': item['precision'], 'unit': item['unit'],
                   'category': item['category'], 'model': item['model'], 'condition': 'disposed',
                   'identity': item['identity'], 'notes': item['notes'], 'photos': item['photos']}
        transaction_item(conn, payload, validate_item(payload), True, manage_transaction=False)

    @app.post('/api/locations/<loc_id>/audits/<audit_id>/revert')
    def revert_location_audit(loc_id, audit_id):
        from app import identifier, text
        loc_id, audit_id = identifier(loc_id), identifier(audit_id)
        payload = body()
        if set(payload) - REVERT_FIELDS:
            fail(400, 'audit_invalid', '请求里有无法识别的字段')
        operation_id = identifier(payload.get('operation_id'))
        reason = text(payload.get('reason', ''), 250)
        if not reason:
            fail(400, 'audit_invalid', '请填写撤销原因')
        digest = digest_of({'audit_id': audit_id, 'reason': reason})
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, KIND_REVERT, audit_id, digest,
                              conflict='该撤销编号已用于其他内容')
            if previous is not None:
                return jsonify(previous)
            location_row(conn, loc_id)
            audit = conn.execute('SELECT * FROM location_audits WHERE id=? AND location_id=?',
                                 (audit_id, loc_id)).fetchone()
            if not audit:
                abort(404)
            if audit['status'] != 'completed':
                fail(409, 'audit_not_latest', '这次巡检已经撤销')
            latest = conn.execute(
                '''SELECT id FROM location_audits WHERE location_id=? AND status='completed'
                   ORDER BY completed_at DESC, id DESC LIMIT 1''', (loc_id,)).fetchone()
            if latest['id'] != audit_id:
                fail(409, 'audit_not_latest', '只能撤销该位置最近一次未撤销的巡检')
            created = conn.execute(
                '''SELECT item_id FROM location_audit_lines
                   WHERE audit_id=? AND kind='extra_item' AND item_id IS NOT NULL ORDER BY id''',
                (audit_id,)).fetchall()
            for row in created:
                item = conn.execute('SELECT version, condition FROM items WHERE id=?', (row['item_id'],)).fetchone()
                if not item or item['version'] != 1 or item['condition'] == 'disposed':
                    fail(409, 'audit_revert_conflict', '巡检新建的物品已被修改，请先处理后再撤销这次巡检',
                         item_id=row['item_id'])
            usage_rows = conn.execute(
                '''SELECT item_id, usage_before, usage_after FROM location_audit_lines
                   WHERE audit_id=? AND usage_after IS NOT NULL ORDER BY id''', (audit_id,)).fetchall()
            for row in usage_rows:
                item = conn.execute('SELECT usage_frequency FROM items WHERE id=?', (row['item_id'],)).fetchone()
                if not item or item['usage_frequency'] != row['usage_after']:
                    fail(409, 'audit_revert_conflict', '这次记下的使用频率已被修改，请先处理后再撤销这次巡检',
                         item_id=row['item_id'])
            reopened_rows = conn.execute(
                '''SELECT id FROM location_audit_lines WHERE resolved_by=? AND audit_id<>? AND status='closed' ''',
                (audit_id, audit_id)).fetchall()
            disposed = []
            for index, row in enumerate(created):
                dispose_created(conn, row['item_id'], child_id(operation_id, f'dispose:{index}'), reason)
                disposed.append(row['item_id'])
            restored_usage = []
            for index, row in enumerate(usage_rows):
                current = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (row['item_id'],)).fetchone())
                write_item(conn, current, child_id(operation_id, f'restore-usage:{index}'), reason,
                           usage_frequency=row['usage_before'])
                restored_usage.append(row['item_id'])
            if reopened_rows:
                conn.execute(
                    '''UPDATE location_audit_lines SET status='open', resolved_by=NULL
                       WHERE resolved_by=? AND audit_id<>? AND status='closed' ''', (audit_id, audit_id))
            conn.execute("UPDATE location_audit_lines SET status='void' WHERE audit_id=?", (audit_id,))
            stamp = now()
            conn.execute('UPDATE location_audits SET status=?, reverted_at=? WHERE id=?',
                         ('reverted', stamp, audit_id))
            result = {'id': operation_id, 'audit_id': audit_id, 'location_id': loc_id, 'reverted': True,
                      'reason': reason, 'disposed_item_ids': disposed,
                      'restored_usage_item_ids': restored_usage,
                      'reopened_finding_ids': [row['id'] for row in reopened_rows]}
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, KIND_REVERT, audit_id, digest, json.dumps(result), stamp))
        return jsonify(result)

    def resident_count(conn, loc_id):
        return conn.execute(
            f'''SELECT COUNT(*) FROM items WHERE location_id=?
                AND condition NOT IN ({",".join("?" * len(EXCLUDED_CONDITIONS))})''',
            (loc_id, *EXCLUDED_CONDITIONS)).fetchone()[0]

    @app.get('/api/audits/due')
    def locations_due_for_audit():
        conn = app.db()
        stamp = now()
        counts = change_counts(conn, stamp)
        due_rows = []
        for row in conn.execute('SELECT * FROM locations ORDER BY code, name'):
            location = dict(row)
            if blocked_reason(location):
                continue
            changes = counts.get(location['id'], 0)
            interval = interval_for(changes)
            last = latest_completed(conn, location['id'])
            due, due_reason, next_due = due_state(last, interval, stamp)
            if not due:
                continue
            due_rows.append({
                'location_id': location['id'], 'name': location['name'], 'code': location['code'],
                'path': lineage(conn, location), 'archived': bool(location['archived']),
                'due': True, 'due_reason': due_reason, 'interval_days': interval,
                'change_count': changes, 'next_due_at': next_due,
                'resident_count': resident_count(conn, location['id']),
                'open_missing_count': conn.execute(
                    '''SELECT COUNT(*) FROM location_audit_lines
                       WHERE location_id=? AND kind='missing' AND status='open' ''',
                    (location['id'],)).fetchone()[0],
                'last_completed_at': last['completed_at'] if last else None})
        due_rows.sort(key=lambda row: (0 if row['due_reason'] == 'overdue' else 1,
                                       row['next_due_at'] or '', -row['resident_count'], row['name']))
        return jsonify(rule=RULE, locations=due_rows)

    @app.get('/api/audits/findings')
    def missing_findings():
        conn = app.db()
        stamp = now()
        rows = conn.execute(
            '''SELECT * FROM location_audit_lines WHERE kind='missing' AND status='open'
               ORDER BY created_at, id''').fetchall()
        return jsonify(findings=[missing_finding(conn, row, stamp, with_place=True) for row in rows])

    @app.post('/api/audits/findings/<int:finding_id>/place')
    def place_found_item(finding_id):
        from app import identifier, text
        payload = body()
        if set(payload) - PLACE_FIELDS:
            fail(400, 'audit_invalid', '请求里有无法识别的字段')
        operation_id = identifier(payload.get('operation_id'))
        reason = text(payload.get('reason', ''), 250)
        if not reason:
            fail(400, 'audit_invalid', '请填写归位原因')
        target_id = identifier(payload.get('location_id'))
        digest = digest_of({'finding_id': finding_id, 'location_id': target_id, 'reason': reason})
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, KIND_PLACE, str(finding_id), digest,
                              conflict='该归位编号已用于其他内容')
            if previous is not None:
                return jsonify(previous)
            row = conn.execute('SELECT * FROM location_audit_lines WHERE id=?', (finding_id,)).fetchone()
            if not row or row['kind'] != 'missing':
                abort(404)
            if row['status'] != 'open':
                fail(409, 'audit_finding_closed', '这条待查已经关闭')
            target = location_row(conn, target_id)
            if system_of(target) == 'unlocated':
                fail(400, 'audit_not_auditable', '未定位不是归位处。请选一个能放东西的位置。')
            item_row = conn.execute('SELECT * FROM items WHERE id=?', (row['item_id'],)).fetchone()
            if not item_row:
                fail(409, 'audit_place_conflict', '待查的物品已不在库中')
            item = item_dict(item_row)
            if item['condition'] == 'disposed':
                fail(409, 'audit_place_conflict', '这件已经处理。请先确认是否恢复；系统不会自动改状态。')
            warnings = []
            if target['archived']:
                warnings.append({'code': 'location_archived',
                                 'message': '归位到了已归档的位置。这次不会取消归档。'})
            if system_of(target) == 'carry':
                warnings.append({'code': 'placed_carry',
                                 'message': '已归到随身 / 在用。这个位置不参与在位巡检。'})
            moved = item['location_id'] != target_id
            closed_ids = close_open(conn, "item_id=? AND kind='missing' AND status='open'",
                                    (item['id'],), operation_id)
            version = item['version']
            if moved:
                item_payload = {
                    'id': item['id'], 'operation_id': child_id(operation_id, 'place-item'),
                    'version': item['version'], 'reason': reason, 'name': item['name'],
                    'location_id': target_id, 'quantity': item['quantity'], 'precision': item['precision'],
                    'unit': item['unit'], 'category': item['category'], 'model': item['model'],
                    'condition': item['condition'], 'identity': item['identity'],
                    'notes': item['notes'], 'photos': item['photos']}
                updated = transaction_item(conn, item_payload, validate_item(item_payload), True,
                                           manage_transaction=False)
                version = updated['version']
            stamp = now()
            result = {'id': operation_id, 'finding_id': finding_id, 'item_id': item['id'],
                      'name': item['name'], 'from_location_id': item['location_id'],
                      'location_id': target_id, 'moved': moved, 'version': version,
                      'closed_finding_ids': closed_ids, 'reason': reason, 'warnings': warnings}
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, KIND_PLACE, str(finding_id), digest, json.dumps(result), stamp))
        return jsonify(result), 201

    @app.post('/api/audits/idle')
    def decide_idle_candidate():
        from app import identifier, text
        payload = body()
        if set(payload) - IDLE_FIELDS:
            fail(400, 'audit_invalid', '请求里有无法识别的字段')
        operation_id = identifier(payload.get('operation_id'))
        reason = text(payload.get('reason', ''), 250)
        if not reason:
            fail(400, 'audit_invalid', '请填写处理原因')
        action = payload.get('action')
        if action not in IDLE_ACTIONS:
            fail(400, 'audit_invalid', '处置只能是保留、送人、卖掉或丢弃')
        item_id = identifier(payload.get('item_id'))
        loc_id = identifier(payload.get('location_id'))
        digest = digest_of({'action': action, 'item_id': item_id, 'location_id': loc_id, 'reason': reason})
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, KIND_IDLE, item_id, digest,
                              conflict='该处理编号已用于其他内容')
            if previous is not None:
                return jsonify(previous)
            location = location_row(conn, loc_id)
            blocked = blocked_reason(location)
            if blocked:
                fail(400, 'audit_not_auditable', blocked)
            row = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
            if not row:
                abort(404)
            item = item_dict(row)
            stamp = now()
            if item['condition'] == 'disposed':
                fail(409, 'idle_already_settled', '这件已经处理。要改去向请先撤销那次处理；系统不会自动再写一次。')
            if item['location_id'] != loc_id or idle_of(item, stamp, open_missing_ids(conn, loc_id)) is None:
                fail(409, 'idle_not_candidate', '这件现在不是这个位置的闲置候选。')
            if action == 'keep':
                notes = note_with(item['notes'], KEEP_PREFIX, f'复盘：{stamp[:10]} 保留')
                condition = item['condition']
            else:
                notes = note_with(item['notes'], DISPOSE_PREFIX, f'处置：{IDLE_ACTIONS[action]}')
                condition = 'disposed'
            updated, history_id = write_item(
                conn, item, child_id(operation_id, 'idle-item'), reason, notes=notes, condition=condition)
            result = {'id': operation_id, 'item_id': item_id, 'name': item['name'],
                      'location_id': loc_id, 'action': action, 'action_label': IDLE_ACTIONS[action],
                      'condition': updated['condition'], 'notes': updated['notes'],
                      'version': updated['version'], 'history_id': history_id, 'reason': reason}
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, KIND_IDLE, item_id, digest, json.dumps(result), stamp))
        return jsonify(result), 201
