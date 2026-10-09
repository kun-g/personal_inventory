"""One location inspection at a time: checklist in, findings and optional new items out.

Callers do not pass a version. The write compares the submitted item ids with the
rows still expected at this location, and a mismatch returns the current ids.
Missing items stay in place; "待查" is an open finding, not a condition or a deletion.
An extra becomes an item only when it already has a user photo.
"""
import hashlib
import json
import uuid
from datetime import datetime, timedelta

from flask import abort, jsonify

from locations import SYSTEM_TYPES
from operation_receipts import replay

LINE_FIELDS = {'item_id', 'result', 'note'}
EXTRA_FIELDS = {'name', 'note', 'photos', 'observation_id'}
EXCLUDED_CONDITIONS = ('disposed', 'incoming')


def install(app, transaction_item, validate_item, item_dict, body, now):
    def fail(status, code, message, **details):
        response = jsonify(error=message, code=code, **details)
        response.status_code = status
        abort(response)

    def child_id(operation_id, name):
        return str(uuid.uuid5(uuid.UUID(operation_id), name))

    def due_at(completed_at, interval_days):
        return (datetime.fromisoformat(completed_at) + timedelta(days=interval_days)).isoformat()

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
                created_at TEXT NOT NULL)''')
            conn.execute('''CREATE INDEX IF NOT EXISTS location_audits_loc
                ON location_audits(location_id, status, completed_at)''')
            conn.execute('''CREATE INDEX IF NOT EXISTS location_audit_lines_open
                ON location_audit_lines(location_id, status, kind)''')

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
                    observation_id=None, note='', resolved_by=None):
        return conn.execute('''INSERT INTO location_audit_lines
            (audit_id,location_id,kind,item_id,observation_id,name,note,status,resolved_by,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (audit_id, loc_id, kind, item_id, observation_id, name, note, status, resolved_by, stamp)).lastrowid

    def close_open(conn, where, params, resolved_by):
        rows = conn.execute(f'SELECT id FROM location_audit_lines WHERE {where}', params).fetchall()
        if rows:
            conn.execute(f"UPDATE location_audit_lines SET status='closed', resolved_by=? WHERE {where}",
                         (resolved_by, *params))
        return [row['id'] for row in rows]

    @app.get('/api/locations/<loc_id>/audit')
    def location_audit_plan(loc_id):
        from app import identifier
        loc_id = identifier(loc_id)
        conn = app.db()
        location = location_row(conn, loc_id)
        reason = blocked_reason(location)
        expected = [] if reason else expected_items(conn, loc_id)
        open_rows = conn.execute(
            '''SELECT * FROM location_audit_lines WHERE location_id=? AND status='open' ORDER BY id''',
            (loc_id,)).fetchall()
        findings = []
        for row in open_rows:
            if row['kind'] == 'missing':
                current = conn.execute('SELECT location_id, name FROM items WHERE id=?', (row['item_id'],)).fetchone()
                findings.append({'kind': 'missing', 'item_id': row['item_id'], 'name': row['name'],
                                 'note': row['note'], 'audit_id': row['audit_id'],
                                 'current_location_id': current['location_id'] if current else None,
                                 'still_here': bool(current and current['location_id'] == loc_id)})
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
        stamp = now()
        if reason:
            due, due_reason, next_due = False, 'not_auditable', None
        elif last is None:
            due, due_reason, next_due = True, 'never', None
        else:
            next_due = due_at(last['completed_at'], last['interval_days'])
            due = datetime.fromisoformat(next_due) <= datetime.fromisoformat(stamp)
            due_reason = 'overdue' if due else 'scheduled'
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
                                  'open_missing': item['id'] in by_item} for item in expected],
                       open_findings=findings, children=children,
                       last_audit=audit_brief(last) if last else None, due=due, due_reason=due_reason,
                       next_due_at=next_due, recent=[audit_brief(row) for row in audits[:8]])

    def line_shapes(raw):
        from app import identifier, text
        parsed = []
        for row in raw:
            if not isinstance(row, dict) or set(row) - LINE_FIELDS:
                fail(400, 'audit_invalid', '清单里有无法识别的字段')
            result = row.get('result')
            if result not in ('present', 'missing'):
                fail(400, 'audit_invalid', '每件物品只能标为在或不在')
            parsed.append({'item_id': identifier(row.get('item_id')), 'result': result,
                           'note': text(row.get('note', ''), 500)})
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
        operation_id = identifier(payload.get('operation_id'))
        reason = text(payload.get('reason', ''), 250)
        if not reason:
            fail(400, 'audit_invalid', '请填写巡检原因')
        interval = payload.get('interval_days', 90)
        if type(interval) is not int or not 30 <= interval <= 365:
            fail(400, 'audit_invalid', '提醒间隔需为 30 到 365 天')
        if not isinstance(payload.get('lines'), list):
            fail(400, 'audit_invalid', '请提交本次应有物品的在位清单')
        extras_raw = payload.get('extras', [])
        if not isinstance(extras_raw, list):
            fail(400, 'audit_invalid', '多出来的物品需为列表')
        lines = line_shapes(payload['lines'])
        extras = extra_shapes(extras_raw)
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, 'location_audit', loc_id, digest,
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
                if line['result'] == 'present':
                    closed_ids.extend(close_open(
                        conn, "location_id=? AND item_id=? AND kind='missing' AND status='open'",
                        (loc_id, item['id']), operation_id))
                    insert_line(conn, operation_id, loc_id, 'present', item['name'], 'closed', stamp,
                                item_id=item['id'], note=line['note'])
                    present_count += 1
                else:
                    insert_line(conn, operation_id, loc_id, 'missing', item['name'], 'open', stamp,
                                item_id=item['id'], note=line['note'])
                    missing_count += 1
                public_lines.append({'item_id': item['id'], 'name': item['name'], 'result': line['result'],
                                     'note': line['note']})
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
            conn.execute('''INSERT INTO location_audits
                (id,location_id,status,reason,interval_days,completed_at,present_count,missing_count,
                 extra_created_count,extra_pending_count) VALUES(?,?,?,?,?,?,?,?,?,?)''',
                (operation_id, loc_id, 'completed', reason, interval, stamp, present_count,
                 missing_count, extra_created, extra_pending))
            result = {'id': operation_id, 'location_id': loc_id, 'status': 'completed', 'reason': reason,
                      'interval_days': interval, 'completed_at': stamp,
                      'next_due_at': due_at(stamp, interval),
                      'counts': {'present': present_count, 'missing': missing_count,
                                 'extra_created': extra_created, 'extra_pending': extra_pending,
                                 'findings_closed': len(closed_ids)},
                      'lines': public_lines, 'extras': public_extras,
                      'closed_finding_ids': closed_ids, 'stale_finding_ids': stale_ids,
                      'warnings': [{'code': 'location_archived',
                                    'message': '该位置已归档。巡检仍记在这个位置上，不会因此删除或恢复归档。'}]
                      if location['archived'] else []}
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'location_audit', loc_id, digest, json.dumps(result), stamp))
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
        operation_id = identifier(payload.get('operation_id'))
        reason = text(payload.get('reason', ''), 250)
        if not reason:
            fail(400, 'audit_invalid', '请填写撤销原因')
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, 'location_audit_revert', audit_id, digest,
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
            reopened_rows = conn.execute(
                '''SELECT id FROM location_audit_lines WHERE resolved_by=? AND audit_id<>? AND status='closed' ''',
                (audit_id, audit_id)).fetchall()
            disposed = []
            for index, row in enumerate(created):
                dispose_created(conn, row['item_id'], child_id(operation_id, f'dispose:{index}'), reason)
                disposed.append(row['item_id'])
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
                      'reopened_finding_ids': [row['id'] for row in reopened_rows]}
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'location_audit_revert', audit_id, digest, json.dumps(result), stamp))
        return jsonify(result)
