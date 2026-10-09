"""Project stock: reserve, checkout, return and consume without a second copy of the rules.

Callers name one action. Transactions, receipts, versions and history stay here.
Exact on-hand stock uses available = on_hand - reserved. Checkout deducts on-hand
and releases only this project's reservation, then either holds the quantity or
records consumption. Return moves a hold back onto the same share. Estimate and
unknown quantities accept an intent mark only.

A normal item edit cannot drop on-hand below open reservations, or raise it while
a hold or consumption is still open. After those buckets are back to zero, generic
item history can still restore an intermediate quantity; cancel with this module's
undo, not with a field-level revert.
"""
import hashlib
import json

from flask import abort, jsonify

from operation_receipts import replay
from quantities import quantity_value


def fail(status, code, message, **extra):
    response = jsonify(error=message, code=code, **extra)
    response.status_code = status
    abort(response)


def rounds(value):
    if value is None:
        return None
    return round(float(value), 6)


def same_number(left, right):
    if left is None or right is None:
        return left is None and right is None
    return abs(float(left) - float(right)) <= 1e-6


def positive_quantity(value):
    try:
        number = quantity_value(value)
    except (ValueError, TypeError):
        fail(400, 'invalid', '请填写有效的正数数量')
    number = rounds(number)
    if number <= 0:
        fail(400, 'invalid', '数量必须大于 0')
    return number


def whole_version(value, message):
    if type(value) is not int or value < 1:
        fail(400, 'invalid', message)
    return value


def agent_reason(value):
    if not isinstance(value, str) or not value.strip():
        fail(400, 'invalid', '请填写修改原因')
    reason = value.strip()
    if len(reason) > 250:
        fail(400, 'invalid', '修改原因过长')
    prefixed = reason if reason.startswith('[agent] ') else '[agent] ' + reason
    if len(prefixed) > 250:
        fail(400, 'invalid', '修改原因过长')
    return prefixed


def bucket_sum(conn, item_id, bucket, project_id=None):
    sql = 'SELECT COALESCE(SUM(quantity),0) FROM stock_commitments WHERE item_id=? AND bucket=?'
    args = [item_id, bucket]
    if project_id is not None:
        sql += ' AND project_id=?'
        args.append(project_id)
    return rounds(conn.execute(sql, args).fetchone()[0])


def committed(conn, item_id):
    return (bucket_sum(conn, item_id, 'reserved'),
            bucket_sum(conn, item_id, 'held'),
            bucket_sum(conn, item_id, 'consumed'))


def assert_item_edit(conn, before, fields):
    """Keep shelf edits from breaking open reservations, holds or consumption."""
    reserved, held, consumed = committed(conn, before['id'])
    if reserved <= 1e-9 and held <= 1e-9 and consumed <= 1e-9:
        return
    if fields['precision'] != 'exact' or fields['unit'] != before['unit']:
        fail(409, 'stock_committed', '该物品仍有项目预留、占用或消耗，不能改成非精确数量或更换单位')
    quantity = fields['quantity']
    if quantity is None or quantity + 1e-9 < reserved:
        fail(409, 'stock_committed', '现存量不能少于仍有效的预留', reserved=reserved)
    if held > 1e-9 and quantity > before['quantity'] + 1e-9:
        fail(409, 'stock_committed', '有项目占用时不能上调现存量；请先归还')
    if consumed > 1e-9 and quantity > before['quantity'] + 1e-9:
        fail(409, 'stock_committed', '已有消耗记录时不能上调现存量；请撤销对应的消耗变动')
    if fields['condition'] in ('disposed', 'incoming') and (reserved > 1e-9 or held > 1e-9):
        fail(409, 'stock_committed', '仍有预留或项目占用时不能标成已处理或待到货')


def on_hand_status(item):
    if item['condition'] in ('disposed', 'incoming'):
        return 'not_on_hand', '已处理或待到货的物品不能预留、领用或标注意向'
    if item['precision'] != 'exact':
        return 'quantity_unconfirmed', '估计或未知数量不能预留或领用，请先确认精确数量；目前只能标注意向'
    return None


def require_formal(item):
    reason = on_hand_status(item)
    if reason:
        fail(409, reason[0], reason[1], precision=item['precision'], condition=item['condition'])


def availability(conn, item):
    reserved, held, consumed = committed(conn, item['id'])
    intents = [dict(project_id=row['project_id'], name=row['name']) for row in conn.execute(
        '''SELECT c.project_id, p.name FROM stock_commitments c JOIN projects p ON p.id=c.project_id
           WHERE c.item_id=? AND c.bucket='intent' ORDER BY p.name''', (item['id'],))]
    formal = on_hand_status(item) is None
    on_hand = rounds(item['quantity']) if item['precision'] != 'unknown' else None
    available = rounds(on_hand - reserved) if formal else None
    confirmed = available if formal and item['condition'] == 'usable' and item['identity'] == 'confirmed' else None
    same_model = same_confirmed = None
    if item['precision'] == 'exact' and str(item['model']).strip():
        same_model = same_confirmed = 0.0
        rows = conn.execute('''SELECT * FROM items WHERE model=? AND unit=? AND precision='exact'
            AND condition NOT IN ('disposed','incoming')''', (item['model'], item['unit']))
        for row in rows:
            free = rounds(row['quantity'] - bucket_sum(conn, row['id'], 'reserved'))
            same_model = rounds(same_model + free)
            if row['condition'] == 'usable' and row['identity'] == 'confirmed':
                same_confirmed = rounds(same_confirmed + free)
    return dict(item_id=item['id'], name=item['name'], model=item['model'], unit=item['unit'],
                precision=item['precision'], condition=item['condition'], identity=item['identity'],
                on_hand=on_hand, reserved=reserved, held=held, consumed=consumed, available=available,
                confirmed_available=confirmed, same_model_available=same_model,
                same_model_confirmed=same_confirmed, formal=formal, intents=intents)


def project_row(conn, project_id):
    row = conn.execute('SELECT * FROM projects WHERE id=?', (project_id,)).fetchone()
    if not row:
        fail(404, 'not_found', '项目不存在')
    return row


def project_dict(row):
    return dict(id=row['id'], name=row['name'], goal=row['goal'], status=row['status'],
                version=row['version'], created_at=row['created_at'], updated_at=row['updated_at'])


def project_detail(conn, project_id):
    project = project_row(conn, project_id)
    commitments = [dict(project_id=row['project_id'], item_id=row['item_id'], name=row['name'],
                        model=row['model'], location_id=row['location_id'], bucket=row['bucket'],
                        quantity=rounds(row['quantity']), unit=row['unit'])
                   for row in conn.execute(
                       '''SELECT c.*, i.name, i.model, i.location_id FROM stock_commitments c
                          JOIN items i ON i.id=c.item_id WHERE c.project_id=?
                          ORDER BY i.name, c.bucket''', (project_id,))]
    movements = [dict(id=row['id'], action=row['action'], item_id=row['item_id'],
                      quantity=rounds(row['quantity']), unit=row['unit'], disposition=row['disposition'],
                      reason=row['reason'], created_at=row['created_at'])
                 for row in conn.execute(
                     'SELECT * FROM stock_movements WHERE project_id=? ORDER BY id', (project_id,))]
    item_ids = []
    for row in commitments:
        if row['item_id'] not in item_ids:
            item_ids.append(row['item_id'])
    items = []
    for item_id in item_ids:
        items.append(availability(conn, conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()))
    return dict(project=project_dict(project), commitments=commitments, movements=movements, items=items)


def share_state(conn, project_id, item):
    rows = {row['bucket']: row['quantity'] for row in conn.execute(
        'SELECT bucket, quantity FROM stock_commitments WHERE project_id=? AND item_id=?',
        (project_id, item['id']))}
    return dict(quantity=rounds(item['quantity']), precision=item['precision'], unit=item['unit'],
                version=item['version'], reserved=rounds(rows.get('reserved') or 0),
                held=rounds(rows.get('held') or 0), consumed=rounds(rows.get('consumed') or 0),
                intent='intent' in rows)


def same_state(left, right):
    for key in ('precision', 'unit', 'version', 'intent'):
        if left.get(key) != right.get(key):
            return False
    return all(same_number(left.get(key), right.get(key))
               for key in ('quantity', 'reserved', 'held', 'consumed'))


def set_bucket(conn, project_id, item_id, bucket, quantity, unit):
    if bucket != 'intent' and (quantity is None or quantity <= 1e-9):
        conn.execute('DELETE FROM stock_commitments WHERE project_id=? AND item_id=? AND bucket=?',
                     (project_id, item_id, bucket))
        return
    if bucket == 'intent':
        conn.execute('''INSERT INTO stock_commitments(project_id,item_id,bucket,quantity,unit) VALUES(?,?,'intent',NULL,?)
                        ON CONFLICT(project_id,item_id,bucket) DO UPDATE SET unit=excluded.unit''',
                     (project_id, item_id, unit))
        return
    conn.execute('''INSERT INTO stock_commitments(project_id,item_id,bucket,quantity,unit) VALUES(?,?,?,?,?)
                    ON CONFLICT(project_id,item_id,bucket) DO UPDATE SET quantity=excluded.quantity, unit=excluded.unit''',
                 (project_id, item_id, bucket, quantity, unit))


def set_quantity(conn, item, quantity, reason, now, item_dict):
    if same_number(item['quantity'], quantity):
        return item
    before = item_dict(item)
    conn.execute('UPDATE items SET quantity=?, updated_at=?, version=version+1 WHERE id=?',
                 (quantity, now(), item['id']))
    after_row = conn.execute('SELECT * FROM items WHERE id=?', (item['id'],)).fetchone()
    conn.execute('INSERT INTO history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
                 (item['id'], json.dumps(before), json.dumps(item_dict(after_row)), reason, now()))
    return after_row


def apply_buckets(conn, project_id, item, state):
    for bucket in ('reserved', 'held', 'consumed'):
        set_bucket(conn, project_id, item['id'], bucket, state[bucket], item['unit'])
    if state['intent']:
        set_bucket(conn, project_id, item['id'], 'intent', None, item['unit'])
    else:
        conn.execute("DELETE FROM stock_commitments WHERE project_id=? AND item_id=? AND bucket='intent'",
                     (project_id, item['id']))


def load_item(conn, item_id):
    item = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
    if not item:
        fail(404, 'not_found', '物品不存在')
    return item


def bump_project(conn, project_id, now):
    conn.execute('UPDATE projects SET version=version+1, updated_at=? WHERE id=?', (now(), project_id))


def record_movement(conn, project_id, item_id, action, quantity, unit, disposition, before, after, reason, operation_id, now):
    return conn.execute('''INSERT INTO stock_movements(
        project_id,item_id,action,quantity,unit,disposition,before_json,after_json,reason,operation_id,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)''', (
            project_id, item_id, action, quantity, unit, disposition,
            json.dumps(before), json.dumps(after), reason, operation_id, now())).lastrowid


def open_project(project, action):
    if project['status'] != 'open' and action in ('intend', 'reserve', 'checkout'):
        fail(409, 'project_closed', '项目已关闭，不能新增预留或领用；仍可释放、归还、消耗或撤销')


def digest_of(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def commit(conn, kind, scope_id, operation_id, digest, build, now):
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        previous = replay(conn, operation_id, kind, scope_id, digest)
        if previous is not None:
            return previous, True
        result = build()
        conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                     (operation_id, kind, scope_id, digest, json.dumps(result), now()))
        return result, False


def perform_create(conn, payload, reason, operation_id, now, identifier):
    project_id = identifier(payload.get('id') or operation_id)
    name = payload.get('name')
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        fail(400, 'invalid', '请填写不超过 80 字的项目名称')
    goal = payload.get('goal') or ''
    if not isinstance(goal, str) or len(goal.strip()) > 500:
        fail(400, 'invalid', '项目目标过长')
    name, goal = name.strip(), goal.strip()

    def build():
        if conn.execute('SELECT 1 FROM projects WHERE id=?', (project_id,)).fetchone():
            fail(409, 'project_exists', '项目已存在')
        conn.execute('INSERT INTO projects(id,name,goal,status,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                     (project_id, name, goal, 'open', now(), now()))
        movement_id = record_movement(conn, project_id, None, 'create', None, None, None, {}, {},
                                      reason, operation_id, now)
        return dict(action='create', movement_id=movement_id, project=project_dict(project_row(conn, project_id)))

    return commit(conn, 'project_create', project_id, operation_id, digest_of(payload), build, now)


def perform_stock(conn, project_id, payload, reason, operation_id, now, item_dict, identifier):
    action = payload.get('action')
    item_actions = {'intend', 'clear_intent', 'reserve', 'release', 'checkout', 'return', 'consume', 'undo'}
    if action not in item_actions | {'close', 'reopen'}:
        fail(400, 'invalid', '不支持的库存动作')
    project_id = identifier(project_id)
    item_id = None
    if action in item_actions:
        item_id = identifier(payload.get('item_id'))
    scope_id = item_id or project_id

    def build():
        project = project_row(conn, project_id)
        whole_version(payload.get('project_version'), '项目版本无效')
        if payload['project_version'] != project['version']:
            fail(409, 'version_conflict', '项目已被修改，请重新查看', project_version=project['version'])
        open_project(project, action)
        if action == 'close':
            if project['status'] == 'closed':
                fail(409, 'project_closed', '项目已经关闭')
            conn.execute("UPDATE projects SET status='closed', version=version+1, updated_at=? WHERE id=?",
                         (now(), project_id))
            movement_id = record_movement(conn, project_id, None, 'close', None, None, None,
                                          dict(status='open'), dict(status='closed'), reason, operation_id, now)
            return dict(action='close', movement_id=movement_id, project=project_dict(project_row(conn, project_id)))
        if action == 'reopen':
            if project['status'] == 'open':
                fail(409, 'invalid', '项目本来就是打开的')
            conn.execute("UPDATE projects SET status='open', version=version+1, updated_at=? WHERE id=?",
                         (now(), project_id))
            movement_id = record_movement(conn, project_id, None, 'reopen', None, None, None,
                                          dict(status='closed'), dict(status='open'), reason, operation_id, now)
            return dict(action='reopen', movement_id=movement_id, project=project_dict(project_row(conn, project_id)))

        item = load_item(conn, item_id)
        whole_version(payload.get('item_version'), '物品版本无效')
        if payload['item_version'] != item['version']:
            fail(409, 'version_conflict', '记录已被修改，请重新查看',
                 item_version=item['version'], project_version=project['version'])
        if 'unit' in payload and payload['unit'] not in (None, item['unit']):
            fail(400, 'unit_mismatch', '单位必须与物品一致，不能换算', unit=item['unit'])
        quantity = None
        disposition = None
        if action in ('reserve', 'release', 'checkout', 'return', 'consume'):
            quantity = positive_quantity(payload.get('quantity'))
        if action == 'intend' and payload.get('quantity') is not None:
            fail(400, 'invalid', '意向不记录数量')
        if action == 'checkout':
            disposition = payload.get('disposition')
            if disposition not in ('hold', 'consume'):
                fail(400, 'invalid', '领用需要 disposition=hold 或 consume')
        before = share_state(conn, project_id, item)
        if action == 'intend':
            status = on_hand_status(item)
            if status and status[0] == 'not_on_hand':
                fail(409, status[0], status[1], precision=item['precision'], condition=item['condition'])
            if before['intent']:
                fail(409, 'already_intended', '该项目已经标过这项意向')
            set_bucket(conn, project_id, item_id, 'intent', None, item['unit'])
        elif action == 'clear_intent':
            if not before['intent']:
                fail(409, 'not_found', '没有可清除的意向')
            conn.execute("DELETE FROM stock_commitments WHERE project_id=? AND item_id=? AND bucket='intent'",
                         (project_id, item_id))
        elif action == 'undo':
            undo_movement(conn, project, item, payload, before, reason, operation_id, now, item_dict)
        else:
            require_formal(item)
            change_stock(conn, project, item, action, quantity, disposition, before, reason, now, item_dict)
        if action != 'undo':
            # Undo writes its own movement after restoring state. Other actions snapshot the result here.
            item = load_item(conn, item_id)
            after = share_state(conn, project_id, item)
            movement_id = record_movement(conn, project_id, item_id, action, quantity, item['unit'], disposition,
                                          before, after, reason, operation_id, now)
        else:
            movement_id = conn.execute(
                'SELECT id FROM stock_movements WHERE operation_id=?', (operation_id,)).fetchone()['id']
        bump_project(conn, project_id, now)
        fresh = load_item(conn, item_id)
        return dict(action=action, movement_id=movement_id, project=project_dict(project_row(conn, project_id)),
                    availability=availability(conn, fresh))

    return commit(conn, 'project_stock', scope_id, operation_id, digest_of(payload), build, now)


def change_stock(conn, project, item, action, quantity, disposition, before, reason, now, item_dict):
    """Apply one exact-quantity movement. Checkout cannot spend another project's reservation."""
    project_id, item_id = project['id'], item['id']
    if action == 'reserve':
        free = rounds(item['quantity'] - bucket_sum(conn, item_id, 'reserved'))
        if quantity > free + 1e-9:
            fail(409, 'insufficient_available', '可用量不足', available=free, requested=quantity)
        set_bucket(conn, project_id, item_id, 'reserved', rounds(before['reserved'] + quantity), item['unit'])
    elif action == 'release':
        if quantity > before['reserved'] + 1e-9:
            fail(409, 'insufficient_reserved', '预留量不足', reserved=before['reserved'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'reserved', rounds(before['reserved'] - quantity), item['unit'])
    elif action == 'checkout':
        others = rounds(bucket_sum(conn, item_id, 'reserved') - before['reserved'])
        limit = rounds(item['quantity'] - others)
        if quantity > limit + 1e-9:
            fail(409, 'insufficient_available', '不能领用其他项目已预留的数量',
                 available=rounds(limit - before['reserved']), reserved=before['reserved'], requested=quantity)
        released = min(quantity, before['reserved'])
        set_bucket(conn, project_id, item_id, 'reserved', rounds(before['reserved'] - released), item['unit'])
        set_quantity(conn, item, rounds(item['quantity'] - quantity), reason, now, item_dict)
        if disposition == 'hold':
            set_bucket(conn, project_id, item_id, 'held', rounds(before['held'] + quantity), item['unit'])
        else:
            set_bucket(conn, project_id, item_id, 'consumed', rounds(before['consumed'] + quantity), item['unit'])
    elif action == 'return':
        if quantity > before['held'] + 1e-9:
            fail(409, 'insufficient_held', '项目占用不足，消耗掉的数量不能靠归还加回',
                 held=before['held'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'held', rounds(before['held'] - quantity), item['unit'])
        set_quantity(conn, item, rounds(item['quantity'] + quantity), reason, now, item_dict)
    elif action == 'consume':
        if quantity > before['held'] + 1e-9:
            fail(409, 'insufficient_held', '只能把已经领用占用的数量记为消耗',
                 held=before['held'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'held', rounds(before['held'] - quantity), item['unit'])
        set_bucket(conn, project_id, item_id, 'consumed', rounds(before['consumed'] + quantity), item['unit'])
    else:
        fail(400, 'invalid', '不支持的库存动作')


def undo_movement(conn, project, item, payload, current, reason, operation_id, now, item_dict):
    movement_id = payload.get('movement_id')
    if type(movement_id) is not int or movement_id < 1:
        fail(400, 'invalid', '库存变动编号无效')
    movement = conn.execute('SELECT * FROM stock_movements WHERE id=?', (movement_id,)).fetchone()
    if not movement or movement['project_id'] != project['id'] or movement['item_id'] != item['id']:
        fail(404, 'not_found', '没有这条库存变动')
    if movement['action'] in ('create', 'close', 'reopen', 'undo'):
        fail(409, 'movement_not_reversible', '这条记录不能再用撤销动作反向执行')
    latest = conn.execute('SELECT id FROM stock_movements WHERE item_id=? ORDER BY id DESC LIMIT 1',
                          (item['id'],)).fetchone()
    if latest['id'] != movement['id']:
        fail(409, 'movement_not_reversible', '只能撤销该物品的最新一条库存变动')
    after = json.loads(movement['after_json'])
    if not same_state(current, after):
        fail(409, 'movement_not_reversible', '物品在这条变动之后又被修改，请用释放或归还')
    before = json.loads(movement['before_json'])
    apply_buckets(conn, project['id'], item, before)
    set_quantity(conn, item, before['quantity'], reason, now, item_dict)
    fresh = load_item(conn, item['id'])
    restored = share_state(conn, project['id'], fresh)
    # Quantity changes advance the item version, so the restored share matches the
    # earlier snapshot on every field except that new version.
    if not same_state({**restored, 'version': before['version']}, before):
        fail(409, 'movement_not_reversible', '撤销后的数量与原来不一致')
    record_movement(conn, project['id'], item['id'], 'undo', movement['quantity'], item['unit'],
                    movement['disposition'], current, share_state(conn, project['id'], fresh),
                    reason, operation_id, now)


def install(app, body, identifier, text, now, item_dict):
    with app.app_context():
        conn = app.db()
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS projects(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL CHECK(status IN ('open','closed')),
          version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS stock_commitments(
          project_id TEXT NOT NULL REFERENCES projects(id),
          item_id TEXT NOT NULL REFERENCES items(id),
          bucket TEXT NOT NULL CHECK(bucket IN ('intent','reserved','held','consumed')),
          quantity REAL, unit TEXT NOT NULL,
          PRIMARY KEY(project_id, item_id, bucket),
          CHECK(quantity IS NULL OR quantity>0),
          CHECK((bucket='intent' AND quantity IS NULL) OR (bucket!='intent' AND quantity IS NOT NULL)));
        CREATE INDEX IF NOT EXISTS stock_commitments_item ON stock_commitments(item_id);
        CREATE TABLE IF NOT EXISTS stock_movements(
          id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
          item_id TEXT REFERENCES items(id), action TEXT NOT NULL, quantity REAL, unit TEXT,
          disposition TEXT, before_json TEXT NOT NULL, after_json TEXT NOT NULL,
          reason TEXT NOT NULL, operation_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS stock_movements_item ON stock_movements(item_id, id);
        ''')
        conn.commit()

    def reason_for(payload):
        return agent_reason(payload.get('reason', ''))

    @app.post('/api/agent/projects')
    def agent_create_project():
        payload = body()
        reason = reason_for(payload)
        operation_id = identifier(payload.get('operation_id'))
        result, replayed = perform_create(app.db(), payload, reason, operation_id, now, identifier)
        return jsonify(result), 200 if replayed else 201

    @app.get('/api/agent/projects')
    def agent_list_projects():
        rows = app.db().execute('SELECT * FROM projects ORDER BY created_at, id').fetchall()
        return jsonify(projects=[project_dict(row) for row in rows])

    @app.get('/api/agent/projects/<project_id>')
    def agent_project(project_id):
        return jsonify(project_detail(app.db(), identifier(project_id)))

    @app.post('/api/agent/projects/<project_id>/stock')
    def agent_project_stock(project_id):
        payload = body()
        reason = reason_for(payload)
        operation_id = identifier(payload.get('operation_id'))
        result, _replayed = perform_stock(app.db(), project_id, payload, reason, operation_id, now, item_dict, identifier)
        return jsonify(result)

    @app.get('/api/agent/items/<item_id>/availability')
    def agent_availability(item_id):
        return jsonify(availability(app.db(), load_item(app.db(), identifier(item_id))))
