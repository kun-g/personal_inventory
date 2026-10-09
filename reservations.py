"""Project stock domain. Public reads: availability/project_detail; writes are Commands.

Reservations stay on the shelf; checkout releases reservations and changes on-hand
in the same operation. Holds return only to their source share. Partial transfers
split a share without moving its commitments. Uncertain quantities accept intent.
"""
import json

from decimal import Decimal

from flask import abort, jsonify, request

from project_operations import Command, Context, Result, apply
from quantities import quantity_value

__all__ = ['CreateProject', 'ProjectStock', 'MoveStock', 'availability', 'project_detail',
           'assert_item_edit', 'assert_item_revert', 'install']


def fail(status, code, message, **extra):
    response = jsonify(error=message, code=code, **extra)
    response.status_code = status
    abort(response)


def number(value):
    if value is None:
        return None
    return float(value)


def same_number(left, right):
    if left is None or right is None:
        return left is None and right is None
    return Decimal(str(left)) == Decimal(str(right))


def positive_quantity(value):
    try:
        number = quantity_value(value)
    except (ValueError, TypeError):
        fail(400, 'invalid', '请填写有效的正数数量')
    if number <= 0:
        fail(400, 'invalid', '数量必须大于 0')
    return number


def whole_version(value, message):
    if type(value) is not int or value < 1:
        fail(400, 'invalid', message)
    return value


def exact_result(value):
    result = float(value)
    if Decimal(str(result)) != value:
        fail(409, 'quantity_precision', '数量变化小于库存存储精度，请改用更小的单位并重新盘点')
    return result


def add(left, right):
    return exact_result(Decimal(str(left)) + Decimal(str(right)))


def subtract(left, right):
    return exact_result(Decimal(str(left)) - Decimal(str(right)))


def bucket_sum(conn, item_id, bucket, project_id=None):
    sql = 'SELECT quantity FROM stock_commitments WHERE item_id=? AND bucket=?'
    args = [item_id, bucket]
    if project_id is not None:
        sql += ' AND project_id=?'
        args.append(project_id)
    return float(sum((Decimal(str(row[0])) for row in conn.execute(sql, args)), Decimal(0)))


def committed(conn, item_id):
    return (bucket_sum(conn, item_id, 'reserved'),
            bucket_sum(conn, item_id, 'held'),
            bucket_sum(conn, item_id, 'consumed'))


def assert_item_edit(conn, before, fields):
    """Keep shelf edits from breaking open reservations, holds or consumption."""
    reserved, held, consumed = committed(conn, before['id'])
    if reserved <= 0 and held <= 0 and consumed <= 0:
        return
    if fields['precision'] != 'exact' or fields['unit'] != before['unit']:
        fail(409, 'stock_committed', '该物品仍有项目预留、占用或消耗，不能改成非精确数量或更换单位')
    quantity = fields['quantity']
    if quantity is None or quantity < reserved:
        fail(409, 'stock_committed', '现存量不能少于仍有效的预留', reserved=reserved)
    if held > 0 and quantity > before['quantity']:
        fail(409, 'stock_committed', '有项目占用时不能上调现存量；请先归还')
    if consumed > 0 and quantity > before['quantity']:
        fail(409, 'stock_committed', '已有消耗记录时不能上调现存量；请撤销对应的消耗变动')
    if fields['condition'] in ('disposed', 'incoming') and (reserved > 0 or held > 0):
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
    on_hand = number(item['quantity']) if item['precision'] != 'unknown' else None
    available = subtract(on_hand, reserved) if formal else None
    confirmed = available if formal and item['condition'] == 'usable' and item['identity'] == 'confirmed' else None
    same_model = same_confirmed = None
    if item['precision'] == 'exact' and str(item['model']).strip():
        same_model = same_confirmed = 0.0
        rows = conn.execute('''SELECT * FROM items WHERE model=? AND unit=? AND precision='exact'
            AND condition NOT IN ('disposed','incoming')''', (item['model'], item['unit']))
        for row in rows:
            free = subtract(row['quantity'], bucket_sum(conn, row['id'], 'reserved'))
            same_model = add(same_model, free)
            if row['condition'] == 'usable' and row['identity'] == 'confirmed':
                same_confirmed = add(same_confirmed, free)
    return dict(item_id=item['id'], name=item['name'], model=item['model'], unit=item['unit'],
                precision=item['precision'], condition=item['condition'], identity=item['identity'],
                on_hand=on_hand, reserved=reserved, held=held, consumed=consumed, available=available,
                confirmed_available=confirmed, same_model_available=same_model,
                same_model_confirmed=same_confirmed, formal=formal, intents=intents, projects=[dict(row) for row in conn.execute(
                    '''SELECT c.project_id,p.name,p.status,c.bucket,c.quantity,c.unit
                       FROM stock_commitments c JOIN projects p ON p.id=c.project_id
                       WHERE c.item_id=? ORDER BY p.name,c.bucket''', (item['id'],))])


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
                        quantity=number(row['quantity']), unit=row['unit'])
                   for row in conn.execute(
                       '''SELECT c.*, i.name, i.model, i.location_id FROM stock_commitments c
                          JOIN items i ON i.id=c.item_id WHERE c.project_id=?
                          ORDER BY i.name, c.bucket''', (project_id,))]
    movements = [dict(id=row['id'], action=row['action'], item_id=row['item_id'],
                      quantity=number(row['quantity']), unit=row['unit'], disposition=row['disposition'],
                      reason=row['reason'], actor=row['actor'], operation_id=row['operation_id'], created_at=row['created_at'])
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
    return dict(quantity=number(item['quantity']), precision=item['precision'], unit=item['unit'],
                version=item['version'], reserved=number(rows.get('reserved') or 0),
                held=number(rows.get('held') or 0), consumed=number(rows.get('consumed') or 0),
                intent='intent' in rows)


def same_state(left, right):
    for key in ('precision', 'unit', 'version', 'intent'):
        if left.get(key) != right.get(key):
            return False
    return all(same_number(left.get(key), right.get(key))
               for key in ('quantity', 'reserved', 'held', 'consumed'))


def set_bucket(conn, project_id, item_id, bucket, quantity, unit):
    if bucket != 'intent' and (quantity is None or quantity <= 0):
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


def record_item_history(ctx, item_id, before, after, kind):
    from app import now
    history_id = ctx.conn.execute(
        'INSERT INTO history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
        (item_id, json.dumps(before) if before else None, json.dumps(after), ctx._audit_reason, now())).lastrowid
    ctx.conn.execute('INSERT INTO stock_item_events(item_id,version,history_id,operation_id,actor,kind) VALUES(?,?,?,?,?,?)',
                     (item_id, after['version'], history_id, ctx._operation_id, ctx.actor, kind))


def set_quantity(ctx, item, quantity, reason, now, item_dict):
    if same_number(item['quantity'], quantity):
        return item
    try:
        quantity_value(quantity)
    except ValueError:
        fail(409, 'invalid_quantity', '变动后的数量超出有效范围')
    conn = ctx.conn
    before = item_dict(item)
    conn.execute('UPDATE items SET quantity=?, updated_at=?, version=version+1 WHERE id=?',
                 (quantity, now(), item['id']))
    after_row = conn.execute('SELECT * FROM items WHERE id=?', (item['id'],)).fetchone()
    record_item_history(ctx, item['id'], before, item_dict(after_row), 'project_stock')
    return after_row


def assert_item_revert(conn, current, history):
    """Field snapshots cannot reverse one side of a stock movement, even after settlement."""
    before = json.loads(history['before_json']) if history['before_json'] else None
    event = conn.execute('SELECT MAX(version) FROM stock_item_events WHERE item_id=?',
                         (current['id'],)).fetchone()[0]
    if event is not None and (before is None or before.get('version', 0) < event):
        fail(409, 'stock_committed', '这条历史跨过库存变动，请使用项目释放、归还或库存撤销；盘点请编辑并记录原因')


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


def perform_create(ctx, payload, reason, operation_id, now, identifier):
    conn = ctx.conn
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

    return Result(build(), status=201)


def perform_stock(ctx, project_id, payload, reason, operation_id, now, item_dict, identifier):
    conn = ctx.conn
    action = payload.get('action')
    item_actions = {'intend', 'clear_intent', 'reserve', 'release', 'checkout', 'return', 'consume', 'undo'}
    if not isinstance(action, str) or action not in item_actions | {'close', 'reopen'}:
        fail(400, 'invalid', '不支持的库存动作')
    project_id = identifier(project_id)
    item_id = None
    if action in item_actions:
        item_id = identifier(payload.get('item_id'))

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
            undo_movement(ctx, project, item, payload, before, reason, operation_id, now, item_dict)
        else:
            require_formal(item)
            change_stock(ctx, project, item, action, quantity, disposition, before, reason, now, item_dict)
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

    return build()


def change_stock(ctx, project, item, action, quantity, disposition, before, reason, now, item_dict):
    """Apply one exact-quantity movement. Checkout cannot spend another project's reservation."""
    conn = ctx.conn
    project_id, item_id = project['id'], item['id']
    if action == 'reserve':
        free = subtract(item['quantity'], bucket_sum(conn, item_id, 'reserved'))
        if quantity > free:
            fail(409, 'insufficient_available', '可用量不足', available=free, requested=quantity)
        set_bucket(conn, project_id, item_id, 'reserved', add(before['reserved'], quantity), item['unit'])
    elif action == 'release':
        if quantity > before['reserved']:
            fail(409, 'insufficient_reserved', '预留量不足', reserved=before['reserved'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'reserved', subtract(before['reserved'], quantity), item['unit'])
    elif action == 'checkout':
        others = subtract(bucket_sum(conn, item_id, 'reserved'), before['reserved'])
        limit = subtract(item['quantity'], others)
        if quantity > limit:
            fail(409, 'insufficient_available', '不能领用其他项目已预留的数量',
                 available=subtract(limit, before['reserved']), reserved=before['reserved'], requested=quantity)
        released = min(quantity, before['reserved'])
        set_bucket(conn, project_id, item_id, 'reserved', subtract(before['reserved'], released), item['unit'])
        set_quantity(ctx, item, subtract(item['quantity'], quantity), reason, now, item_dict)
        if disposition == 'hold':
            set_bucket(conn, project_id, item_id, 'held', add(before['held'], quantity), item['unit'])
        else:
            set_bucket(conn, project_id, item_id, 'consumed', add(before['consumed'], quantity), item['unit'])
    elif action == 'return':
        if quantity > before['held']:
            fail(409, 'insufficient_held', '项目占用不足，消耗掉的数量不能靠归还加回',
                 held=before['held'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'held', subtract(before['held'], quantity), item['unit'])
        set_quantity(ctx, item, add(item['quantity'], quantity), reason, now, item_dict)
    elif action == 'consume':
        if quantity > before['held']:
            fail(409, 'insufficient_held', '只能把已经领用占用的数量记为消耗',
                 held=before['held'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'held', subtract(before['held'], quantity), item['unit'])
        set_bucket(conn, project_id, item_id, 'consumed', add(before['consumed'], quantity), item['unit'])
    else:
        fail(400, 'invalid', '不支持的库存动作')


def undo_movement(ctx, project, item, payload, current, reason, operation_id, now, item_dict):
    conn = ctx.conn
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
    set_quantity(ctx, item, before['quantity'], reason, now, item_dict)
    fresh = load_item(conn, item['id'])
    restored = share_state(conn, project['id'], fresh)
    # Quantity changes advance the item version, so the restored share matches the
    # earlier snapshot on every field except that new version.
    if not same_state({**restored, 'version': before['version']}, before):
        fail(409, 'movement_not_reversible', '撤销后的数量与原来不一致')
    record_movement(conn, project['id'], item['id'], 'undo', movement['quantity'], item['unit'],
                    movement['disposition'], current, share_state(conn, project['id'], fresh),
                    reason, operation_id, now)


class CreateProject(Command):
    kind = 'project_create'
    fields = frozenset({'id', 'name', 'goal', 'reason'})

    def __init__(self, payload, *, target=None):
        from app import identifier
        super().__init__(payload, target=identifier(payload.get('id') or payload.get('operation_id')))
        self.payload['id'] = self.target

    def _execute(self, ctx):
        from app import now, identifier
        result = perform_create(ctx, self.payload, ctx._audit_reason, ctx._operation_id, now, identifier)
        ctx.conn.execute('UPDATE stock_movements SET actor=? WHERE operation_id=?', (ctx.actor, ctx._operation_id))
        return result


class ProjectStock(Command):
    kind = 'project_stock'
    fields = frozenset({'action', 'item_id', 'item_version', 'project_version', 'quantity',
                        'unit', 'disposition', 'movement_id', 'reason'})

    def _execute(self, ctx):
        from app import now, identifier, item_dict
        result = perform_stock(ctx, self.target, self.payload, ctx._audit_reason, ctx._operation_id,
                               now, item_dict, identifier)
        ctx.conn.execute('UPDATE stock_movements SET actor=? WHERE operation_id=?', (ctx.actor, ctx._operation_id))
        return result


class MoveStock(Command):
    """Split unreserved exact stock into a new share in another physical location."""
    kind = 'item.move'
    fields = frozenset({'version', 'quantity', 'location_id', 'target_item_id', 'reason'})

    def _execute(self, ctx):
        from app import now, identifier, item_dict, require_location
        conn, payload = ctx.conn, self.payload
        source = load_item(conn, self.target)
        whole_version(payload.get('version'), '物品版本无效')
        if source['version'] != payload['version']:
            fail(409, 'version_conflict', '记录已被修改，请重新查看', item_version=source['version'])
        require_formal(source)
        quantity = positive_quantity(payload.get('quantity'))
        free = subtract(source['quantity'], bucket_sum(conn, source['id'], 'reserved'))
        if quantity > free:
            fail(409, 'insufficient_available', '只能移动未预留的现存量', available=free)
        location_id = identifier(payload.get('location_id'))
        require_location(conn, location_id)
        location = conn.execute('SELECT * FROM locations WHERE id=?', (location_id,)).fetchone()
        if location['archived']:
            fail(409, 'location_archived', '请选择未归档的目标位置')
        if location_id == source['location_id']:
            fail(400, 'same_location', '请选择不同的目标位置')
        target_id = identifier(payload.get('target_item_id') or ctx._operation_id)
        if conn.execute('SELECT 1 FROM items WHERE id=?', (target_id,)).fetchone():
            fail(409, 'item_exists', '目标份额编号已存在')
        target = dict(source)
        target.update(id=target_id, location_id=location_id, quantity=quantity, version=1,
                      source=None, created_at=now(), updated_at=now())
        conn.execute(f'INSERT INTO items({",".join(target)}) VALUES({",".join("?" for _ in target)})',
                     tuple(target.values()))
        record_item_history(ctx, target_id, None, item_dict(target), 'item.move')
        fresh = set_quantity(ctx, source, subtract(source['quantity'], quantity), ctx._audit_reason, now, item_dict)
        conn.execute('''INSERT INTO stock_transfers(operation_id,source_id,target_id,quantity,unit,actor,reason,created_at)
                        VALUES(?,?,?,?,?,?,?,?)''',
                     (ctx._operation_id, source['id'], target_id, quantity, source['unit'], ctx.actor, ctx._audit_reason, now()))
        return dict(source=item_dict(fresh), target=item_dict(target),
                    source_availability=availability(conn, fresh), target_availability=availability(conn, target))


def install(app, body):
    from app import identifier, item_dict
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
        CREATE TABLE IF NOT EXISTS stock_item_events(
          item_id TEXT NOT NULL REFERENCES items(id), version INTEGER NOT NULL,
          history_id INTEGER REFERENCES history(id), operation_id TEXT NOT NULL,
          actor TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(item_id,version));
        CREATE TABLE IF NOT EXISTS stock_transfers(
          operation_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES items(id),
          target_id TEXT NOT NULL REFERENCES items(id), quantity REAL NOT NULL CHECK(quantity>0),
          unit TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);

        ''')
        if 'actor' not in {row['name'] for row in conn.execute('PRAGMA table_info(stock_movements)')}:
            conn.execute("ALTER TABLE stock_movements ADD COLUMN actor TEXT NOT NULL DEFAULT 'mcp'")
        # Upgrade prototype movements so old snapshots receive the same revert protection.
        for movement in conn.execute('SELECT * FROM stock_movements WHERE item_id IS NOT NULL'):
            before, after = json.loads(movement['before_json']), json.loads(movement['after_json'])
            if not same_number(before.get('quantity'), after.get('quantity')):
                conn.execute('''INSERT OR IGNORE INTO stock_item_events(item_id,version,operation_id,actor,kind)
                                VALUES(?,?,?,?,?)''', (movement['item_id'], after['version'],
                                movement['operation_id'], movement['actor'], 'project_stock'))
        conn.commit()

    def response(result):
        response = jsonify(result.value)
        response.status_code = result.status
        if result.replayed:
            response.headers['X-Inventory-Replayed'] = 'true'
        return response

    def context():
        return Context(app.db(), actor='mcp' if request.path.startswith('/api/agent/') else 'web')

    @app.post('/api/projects')
    @app.post('/api/agent/projects')
    def create_project():
        return response(apply(context(), CreateProject(body())))

    @app.get('/api/projects')
    @app.get('/api/agent/projects')
    def list_projects():
        rows = app.db().execute('SELECT * FROM projects ORDER BY created_at, id').fetchall()
        return jsonify(projects=[project_dict(row) for row in rows])

    @app.get('/api/projects/<project_id>')
    @app.get('/api/agent/projects/<project_id>')
    def get_project(project_id):
        # Multiple projections are from the same SQLite read snapshot.
        with app.db():
            app.db().execute('BEGIN')
            return jsonify(project_detail(app.db(), identifier(project_id)))

    @app.post('/api/projects/<project_id>/stock')
    @app.post('/api/agent/projects/<project_id>/stock')
    def project_stock(project_id):
        return response(apply(context(), ProjectStock(body(), target=identifier(project_id))))

    @app.get('/api/items/<item_id>/availability')
    @app.get('/api/agent/items/<item_id>/availability')
    def item_availability(item_id):
        with app.db():
            app.db().execute('BEGIN')
            return jsonify(availability(app.db(), load_item(app.db(), identifier(item_id))))

    @app.get('/api/items/<item_id>')
    def item_detail(item_id):
        with app.db():
            app.db().execute('BEGIN')
            item = load_item(app.db(), identifier(item_id))
            return jsonify(**item_dict(item), availability=availability(app.db(), item))

    @app.post('/api/items/<item_id>/move')
    @app.post('/api/agent/items/<item_id>/move')
    def move_item(item_id):
        return response(apply(context(), MoveStock(body(), target=identifier(item_id))))
