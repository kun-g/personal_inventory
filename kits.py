"""Additive kit prototype (Issue #31): a kit is an item whose component lines point at other
items or at not-yet-registered placeholders. Completeness is derived on read, never stored."""
import hashlib
import json
import uuid

from flask import abort, jsonify

from app import identifier, text
from operation_receipts import replay

UNLOCATED = 'UNLOCATED'
CARRY = 'CARRY'
# Worst status wins when summarising a line; the kit is complete only if every line is present.
STATUSES = {
    'unregistered': '未登记',
    'gone': '已处理',
    'incoming': '未到货',
    'lent': '被借走',
    'broken': '已损坏',
    'short': '数量不足',
    'unknown': '位置未知',
    'elsewhere': '在别处',
    'present': '在套装里',
}


def install(app, body, now):
    with app.app_context():
        app.db().executescript('''
        CREATE TABLE IF NOT EXISTS kits(
            item_id TEXT PRIMARY KEY REFERENCES items(id),
            version INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS item_components(
            id TEXT PRIMARY KEY, kit_id TEXT NOT NULL REFERENCES items(id),
            component_id TEXT REFERENCES items(id), name TEXT NOT NULL DEFAULT '',
            quantity REAL NOT NULL CHECK(quantity>0), unit TEXT NOT NULL,
            lent_to TEXT, note TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL, created_at TEXT NOT NULL,
            CHECK(component_id IS NOT NULL OR name!=''), CHECK(component_id IS NULL OR component_id!=kit_id));
        CREATE UNIQUE INDEX IF NOT EXISTS item_component_once ON item_components(kit_id, component_id)
            WHERE component_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS item_component_reverse ON item_components(component_id);
        CREATE TABLE IF NOT EXISTS kit_history(
            id INTEGER PRIMARY KEY, kit_id TEXT NOT NULL REFERENCES items(id),
            before_json TEXT NOT NULL, after_json TEXT NOT NULL, reason TEXT NOT NULL,
            operation_id TEXT, created_at TEXT NOT NULL);
        ''')
        app.db().commit()

    def item_row(conn, item_id):
        row = conn.execute('''SELECT i.*, l.code AS location_code, l.name AS location_name
                              FROM items i JOIN locations l ON l.id=i.location_id WHERE i.id=?''',
                           (item_id,)).fetchone()
        if row is None:
            abort(404, '物品不存在')
        return row

    def summary(row):
        return {'id': row['id'], 'name': row['name'], 'model': row['model'], 'category': row['category'],
                'quantity': row['quantity'], 'precision': row['precision'], 'unit': row['unit'],
                'condition': row['condition'], 'location_id': row['location_id'],
                'location': row['location_name']}

    def ancestors(conn, location_id):
        chain = []
        while location_id and location_id not in chain:
            chain.append(location_id)
            location_id = conn.execute('SELECT parent_id FROM locations WHERE id=?', (location_id,)).fetchone()[0]
        return chain

    def allocated(conn, component_id):
        return conn.execute('SELECT COALESCE(SUM(quantity),0) FROM item_components WHERE component_id=?',
                            (component_id,)).fetchone()[0]

    def line_status(conn, kit, line, component):
        if component is None:
            return 'unregistered', '尚未入库，只记录了名称'
        if component['condition'] == 'disposed':
            return 'gone', '组件已标记为已处理'
        if component['condition'] == 'incoming':
            return 'incoming', '组件还在路上，不算现存'
        if line['lent_to']:
            return 'lent', '借给 ' + line['lent_to']
        if component['condition'] == 'broken':
            return 'broken', '组件已标记为损坏'
        if component['precision'] == 'exact' and component['quantity'] < allocated(conn, component['id']):
            return 'short', f"现存 {component['quantity']:g}{component['unit']}，各套装共需 {allocated(conn, component['id']):g}"
        if UNLOCATED in (kit['location_code'], component['location_code']):
            return 'unknown', '套装或组件未定位，无法判断是否在一起'
        if kit['location_id'] in ancestors(conn, component['location_id']):
            return 'present', ''
        where = '随身 / 在用' if component['location_code'] == CARRY else component['location_name']
        return 'elsewhere', '在 ' + where

    def lines(conn, kit_id):
        return [dict(row) for row in conn.execute(
            'SELECT * FROM item_components WHERE kit_id=? ORDER BY position,created_at,id', (kit_id,))]

    def view(conn, item_id):
        """Both directions in one read: the item's own component lines and the kits it belongs to."""
        kit = item_row(conn, item_id)
        components = []
        for line in lines(conn, item_id):
            component = item_row(conn, line['component_id']) if line['component_id'] else None
            status, detail = line_status(conn, kit, line, component)
            components.append({'link_id': line['id'], 'name': component['name'] if component else line['name'],
                               'quantity': line['quantity'], 'unit': line['unit'], 'note': line['note'],
                               'lent_to': line['lent_to'], 'item': summary(component) if component else None,
                               'status': status, 'label': STATUSES[status], 'detail': detail})
        counts = {}
        for line in components:
            counts[line['status']] = counts.get(line['status'], 0) + 1
        part_of = []
        for line in conn.execute('SELECT * FROM item_components WHERE component_id=? ORDER BY created_at,id',
                                 (item_id,)):
            parent = item_row(conn, line['kit_id'])
            status, detail = line_status(conn, parent, line, kit)
            part_of.append({'link_id': line['id'], 'kit': summary(parent), 'quantity': line['quantity'],
                            'unit': line['unit'], 'lent_to': line['lent_to'],
                            'status': status, 'label': STATUSES[status], 'detail': detail})
        version = conn.execute('SELECT version FROM kits WHERE item_id=?', (item_id,)).fetchone()
        return {'item': summary(kit), 'version': version[0] if version else 0, 'is_kit': bool(components),
                'complete': bool(components) and all(c['status'] == 'present' for c in components),
                'counts': counts, 'components': components, 'part_of': part_of}

    def quantity(value):
        if type(value) not in (int, float) or not 0 < value <= 1_000_000:
            abort(400, '组件数量必须是正数')
        return float(value)

    def reaches(conn, start, target):
        """True when `target` is already inside `start` (directly or through nested kits)."""
        seen, frontier = set(), [start]
        while frontier:
            current = frontier.pop()
            if current == target:
                return True
            if current in seen:
                continue
            seen.add(current)
            frontier += [r[0] for r in conn.execute(
                'SELECT component_id FROM item_components WHERE kit_id=? AND component_id IS NOT NULL', (current,))]
        return False

    def add(conn, kit_id, change, link_id, position):
        component_id = change.get('component_id')
        note = text(change.get('note', ''), 500)
        amount = quantity(change.get('quantity', 1))
        if component_id is None:
            name = text(change.get('name', ''), 150)
            unit = text(change.get('unit', '件'), 20)
            if not name or not unit:
                abort(400, '未入库的组件需要名称和单位')
        else:
            component_id = identifier(component_id)
            component = item_row(conn, component_id)
            if component['condition'] == 'disposed':
                abort(400, f"{component['name']} 已标记为已处理，不能作为组件")
            if component_id == kit_id or reaches(conn, component_id, kit_id):
                abort(400, '不能把套装放进它自己或它的组件里')
            if conn.execute('SELECT 1 FROM item_components WHERE kit_id=? AND component_id=?',
                            (kit_id, component_id)).fetchone():
                abort(409, '该物品已经是这个套装的组件，请修改原有条目')
            unit = text(change.get('unit', component['unit']), 20)
            if unit != component['unit']:
                abort(400, f"组件单位须与库存单位一致（{component['unit']}），不做换算")
            if component['precision'] == 'exact' and allocated(conn, component_id) + amount > component['quantity']:
                abort(409, f"{component['name']} 现存 {component['quantity']:g}{unit}，不足以再分给这个套装")
            name = ''
        conn.execute('INSERT INTO item_components VALUES(?,?,?,?,?,?,?,?,?,?)',
                     (link_id, kit_id, component_id, name, amount, unit, None, note, position, now()))

    def owned_link(conn, kit_id, link_id):
        row = conn.execute('SELECT * FROM item_components WHERE id=? AND kit_id=?',
                           (identifier(link_id), kit_id)).fetchone()
        if row is None:
            abort(404, '套装中没有这个组件条目')
        return row

    def apply_change(conn, kit_id, change, link_id, position):
        if not isinstance(change, dict):
            abort(400, '每项修改必须是对象')
        action = change.get('action')
        if action == 'add':
            add(conn, kit_id, change, link_id, position)
        elif action == 'remove':
            conn.execute('DELETE FROM item_components WHERE id=?', (owned_link(conn, kit_id, change.get('link_id'))['id'],))
        elif action == 'lend':
            lent_to = text(change.get('lent_to', ''), 150)
            if not lent_to:
                abort(400, '请填写借给谁或哪个项目')
            conn.execute('UPDATE item_components SET lent_to=? WHERE id=?',
                         (lent_to, owned_link(conn, kit_id, change.get('link_id'))['id']))
        elif action == 'return':
            conn.execute('UPDATE item_components SET lent_to=NULL WHERE id=?',
                         (owned_link(conn, kit_id, change.get('link_id'))['id'],))
        else:
            abort(400, '修改类型只能是 add、remove、lend、return')

    def restore(conn, kit_id, snapshot):
        conn.execute('DELETE FROM item_components WHERE kit_id=?', (kit_id,))
        for position, line in enumerate(snapshot):
            if line['component_id'] and reaches(conn, line['component_id'], kit_id):
                abort(409, '恢复后会形成循环包含，请先调整其他套装')
            conn.execute('INSERT INTO item_components VALUES(?,?,?,?,?,?,?,?,?,?)',
                         (line['id'], kit_id, line['component_id'], line['name'], line['quantity'], line['unit'],
                          line['lent_to'], line['note'], position, line['created_at']))

    def write(kit_id, kind, payload, mutate):
        """One transaction: receipt lookup, version check, change, kit history, receipt."""
        operation_id = identifier(payload.get('operation_id'))
        reason = text(payload.get('reason', ''), 250)
        if not reason:
            abort(400, '请填写修改原因')
        declared = {k: payload.get(k) for k in ('changes', 'history_id', 'reason', 'version')}
        digest = hashlib.sha256(json.dumps(declared, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, kind, kit_id, digest)
            if previous is not None:
                return previous
            item_row(conn, kit_id)
            row = conn.execute('SELECT version FROM kits WHERE item_id=?', (kit_id,)).fetchone()
            if payload.get('version') != (row[0] if row else 0):
                abort(409, '套装已被修改，请重新读取后再改')
            before = lines(conn, kit_id)
            mutate(conn, operation_id)
            after = lines(conn, kit_id)
            if before == after:
                abort(400, '没有实际修改')
            conn.execute('''INSERT INTO kits(item_id,version,updated_at) VALUES(?,1,?)
                            ON CONFLICT(item_id) DO UPDATE SET version=version+1, updated_at=excluded.updated_at''',
                         (kit_id, now()))
            cursor = conn.execute('''INSERT INTO kit_history(kit_id,before_json,after_json,reason,operation_id,created_at)
                                     VALUES(?,?,?,?,?,?)''',
                                  (kit_id, json.dumps(before), json.dumps(after), reason, operation_id, now()))
            result = {**view(conn, kit_id), 'history_id': cursor.lastrowid}
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, kind, kit_id, digest, json.dumps(result), now()))
        return result

    @app.get('/api/items/<item_id>/kit')
    def get_kit(item_id):
        return jsonify(view(app.db(), identifier(item_id)))

    @app.get('/api/items/<item_id>/kit/history')
    def kit_history(item_id):
        rows = app.db().execute('SELECT * FROM kit_history WHERE kit_id=? ORDER BY id DESC', (identifier(item_id),))
        return jsonify([{**dict(row), 'before': json.loads(row['before_json']), 'after': json.loads(row['after_json'])}
                        for row in rows])

    @app.post('/api/items/<item_id>/kit')
    def update_kit(item_id):
        payload = body()
        kit_id = identifier(item_id)
        changes = payload.get('changes')
        if not isinstance(changes, list) or not 1 <= len(changes) <= 50:
            abort(400, '请提供 1–50 项组件修改')

        def mutate(conn, operation_id):
            start = conn.execute('SELECT COALESCE(MAX(position)+1,0) FROM item_components WHERE kit_id=?',
                                 (kit_id,)).fetchone()[0]
            for index, change in enumerate(changes):
                # Deterministic link ids: the same operation always names the same lines.
                link_id = str(uuid.uuid5(uuid.UUID(operation_id), str(index)))
                apply_change(conn, kit_id, change, link_id, start + index)

        return jsonify(write(kit_id, 'kit.update', payload, mutate))

    @app.post('/api/items/<item_id>/kit/revert')
    def revert_kit(item_id):
        payload = body()
        kit_id = identifier(item_id)
        history_id = payload.get('history_id')
        if type(history_id) is not int or history_id < 1:
            abort(400, '历史编号无效')

        def mutate(conn, operation_id):
            row = conn.execute('SELECT before_json FROM kit_history WHERE id=? AND kit_id=?',
                               (history_id, kit_id)).fetchone()
            if row is None:
                abort(404, '该套装没有这条历史')
            restore(conn, kit_id, json.loads(row['before_json']))

        return jsonify(write(kit_id, 'kit.revert', payload, mutate))
