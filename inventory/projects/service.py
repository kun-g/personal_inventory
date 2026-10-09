"""Project stock domain. Public reads: availability/project_detail; writes are Commands.

Reservations stay on the shelf; checkout releases reservations and changes on-hand
in the same operation. Holds return only to their source share. Partial transfers
split a share without moving its commitments. Uncertain quantities accept intent.
"""
import json

from decimal import Decimal

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.errors import DomainError
from inventory.values import identifier, now
from inventory.quantities import quantity_value
from inventory.db import immediate
from inventory.items.service import (change_stock_quantity, initialize_stock,
                                     backfill_stock_events)

__all__ = ['CreateProject', 'ProjectStock', 'availability', 'project_detail',
           'assert_item_edit', 'initialize', 'require_formal', 'positive_quantity',
           'bucket_sum', 'clear_item_intents', 'subtract', 'load_item', 'project_dict']


def fail(code, message, **extra):
    raise DomainError(code, message, details=extra)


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
        fail('invalid', '请填写有效的正数数量')
    if number <= 0:
        fail('invalid', '数量必须大于 0')
    return number


def whole_version(value, message):
    if type(value) is not int or value < 1:
        fail('invalid', message)
    return value


def exact_result(value):
    result = float(value)
    if Decimal(str(result)) != value:
        fail('quantity_precision', '数量变化小于库存存储精度，请改用更小的单位并重新盘点')
    return result


def add(left, right):
    return exact_result(Decimal(str(left)) + Decimal(str(right)))


def subtract(left, right):
    return exact_result(Decimal(str(left)) - Decimal(str(right)))


def bucket_sum(conn, item_id, bucket, project_id=None, unit=None):
    """Keep exact Decimal totals for comparisons; serialize or validate only at the boundary."""
    sql = 'SELECT quantity FROM stock_commitments WHERE item_id=? AND bucket=?'
    args = [item_id, bucket]
    if bucket == 'consumed':
        sql = 'SELECT quantity FROM stock_consumption WHERE item_id=?'
        args = [item_id]
        if unit is not None:
            sql += ' AND unit=?'
            args.append(unit)
    if project_id is not None:
        sql += ' AND project_id=?'
        args.append(project_id)
    # inventory-sql: allow-dynamic stock_commitments,stock_consumption -- fixed SELECT clauses above; item/project/unit are bound
    return sum((Decimal(str(row[0])) for row in conn.execute(sql, args)), Decimal(0))


def clear_item_intents(conn, item_id):
    """Drop intent rows for one item inside the caller's transaction.

    Reservations and holds stay. A caller that then disposes the item still goes
    through assert_item_edit and is refused while those rows exist.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_commitments'").fetchone():
        return
    conn.execute("DELETE FROM stock_commitments WHERE item_id=? AND bucket='intent'", (item_id,))


def assert_item_edit(conn, before, fields):
    """Keep shelf edits from breaking active reservations and holds; consumption is history."""
    # CLI maintenance can open a pre-F7 snapshot without starting the app/migrations.
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_commitments'").fetchone():
        return
    reserved = bucket_sum(conn, before['id'], 'reserved')
    held = bucket_sum(conn, before['id'], 'held')
    if reserved <= 0 and held <= 0:
        return
    if fields['precision'] != 'exact' or fields['unit'] != before['unit']:
        fail('stock_committed', '该物品仍有项目预留或占用，不能改成非精确数量或更换单位')
    quantity = fields['quantity']
    minimum = reserved + held
    if not same_number(quantity, before['quantity']) and (quantity is None or Decimal(str(quantity)) < minimum):
        fail('stock_committed', '修改后的现存量不能少于有效预留与项目占用之和',
             reserved=float(reserved), held=float(held), minimum=float(minimum))
    if fields['condition'] in ('disposed', 'incoming') and (reserved > 0 or held > 0):
        fail('stock_committed', '仍有预留或项目占用时不能标成已处理或待到货')


def on_hand_status(item):
    if item['condition'] in ('disposed', 'incoming'):
        return 'not_on_hand', '已处理或待到货的物品不能预留、领用或标注意向'
    if item['precision'] != 'exact':
        return 'quantity_unconfirmed', '估计或未知数量不能预留或领用，请先确认精确数量；目前只能标注意向'
    return None


def require_formal(item):
    reason = on_hand_status(item)
    if reason:
        fail(reason[0], reason[1], precision=item['precision'], condition=item['condition'])


def _read_stock(conn):
    """One batch per projection: no per-share/model queries while assembling a project."""
    items = {row['id']: row for row in conn.execute('SELECT * FROM items')}
    rows = [dict(row) for row in conn.execute('''
        SELECT c.item_id,c.project_id,p.name,p.status,c.bucket,c.quantity,c.unit
        FROM stock_commitments c JOIN projects p ON p.id=c.project_id
        UNION ALL
        SELECT c.item_id,c.project_id,p.name,p.status,'consumed',c.quantity,c.unit
        FROM stock_consumption c JOIN projects p ON p.id=c.project_id''')]
    by_item = {}
    for row in rows:
        by_item.setdefault(row['item_id'], []).append(row)
    return items, by_item


def _available(item, commitments):
    if on_hand_status(item) is not None:
        return None
    reserved = sum((Decimal(str(row['quantity'])) for row in commitments
                    if row['bucket'] == 'reserved'), Decimal(0))
    return Decimal(str(item['quantity'])) - reserved


def _availability(item, data):
    items, by_item = data
    rows = by_item.get(item['id'], [])
    totals = {bucket: sum((Decimal(str(row['quantity'])) for row in rows
                          if row['bucket'] == bucket and row['unit'] == item['unit']), Decimal(0))
              for bucket in ('reserved', 'held', 'consumed')}
    free = _available(item, rows)
    available = float(free) if free is not None else None
    confirmed = available if item['condition'] == 'usable' and item['identity'] == 'confirmed' else None
    model_total = model_confirmed = None
    if item['precision'] == 'exact' and str(item['model']).strip():
        model_total = model_confirmed = Decimal(0)
        for peer in items.values():
            if (peer['model'], peer['unit']) != (item['model'], item['unit']):
                continue
            peer_free = _available(peer, by_item.get(peer['id'], []))
            if peer_free is None:
                continue
            model_total += peer_free
            if peer['condition'] == 'usable' and peer['identity'] == 'confirmed':
                model_confirmed += peer_free
    consumed_by_unit = {}
    for row in rows:
        if row['bucket'] == 'consumed':
            consumed_by_unit[row['unit']] = consumed_by_unit.get(row['unit'], Decimal(0)) + Decimal(str(row['quantity']))
    return dict(item_id=item['id'], name=item['name'], model=item['model'], unit=item['unit'],
                precision=item['precision'], condition=item['condition'], identity=item['identity'],
                on_hand=number(item['quantity']), available=available,
                **{key: float(value) for key, value in totals.items()},
                consumed_by_unit={unit: float(value) for unit, value in consumed_by_unit.items()},
                confirmed_available=confirmed, same_model_available=number(model_total),
                same_model_confirmed=number(model_confirmed), formal=free is not None,
                intents=[dict(project_id=row['project_id'], name=row['name']) for row in rows if row['bucket'] == 'intent'],
                projects=[{k: v for k, v in row.items() if k != 'item_id'} for row in rows])


def availability(conn, item):
    return _availability(item, _read_stock(conn))


def project_row(conn, project_id):
    row = conn.execute('SELECT * FROM projects WHERE id=?', (project_id,)).fetchone()
    if not row:
        fail('not_found', '项目不存在')
    return row


def project_dict(row):
    return dict(id=row['id'], name=row['name'], goal=row['goal'], status=row['status'],
                version=row['version'], created_at=row['created_at'], updated_at=row['updated_at'])


def project_detail(conn, project_id):
    project = project_row(conn, project_id)
    data = _read_stock(conn)
    commitments = [dict(project_id=project_id, item_id=item_id, name=data[0][item_id]['name'],
                        model=data[0][item_id]['model'], location_id=data[0][item_id]['location_id'],
                        bucket=row['bucket'], quantity=row['quantity'], unit=row['unit'])
                   for item_id, rows in data[1].items() for row in rows if row['project_id'] == project_id]
    commitments.sort(key=lambda row: (row['name'], row['bucket'], row['unit']))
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
        items.append(_availability(data[0][item_id], data))
    return dict(project=project_dict(project), commitments=commitments, movements=movements, items=items)


def share_state(conn, project_id, item):
    rows = {row['bucket']: row['quantity'] for row in conn.execute(
        'SELECT bucket, quantity FROM stock_commitments WHERE project_id=? AND item_id=?',
        (project_id, item['id']))}
    return dict(quantity=number(item['quantity']), precision=item['precision'], unit=item['unit'],
                version=item['version'], reserved=number(rows.get('reserved') or 0),
                held=number(rows.get('held') or 0), consumed=number(bucket_sum(conn, item['id'], 'consumed', project_id, item['unit'])),
                intent='intent' in rows)


def same_state(left, right):
    for key in ('precision', 'unit', 'version', 'intent'):
        if left.get(key) != right.get(key):
            return False
    return all(same_number(left.get(key), right.get(key))
               for key in ('quantity', 'reserved', 'held', 'consumed'))


def set_bucket(conn, project_id, item_id, bucket, quantity, unit):
    if bucket == 'consumed':
        if quantity is None or quantity <= 0:
            conn.execute('DELETE FROM stock_consumption WHERE project_id=? AND item_id=? AND unit=?',
                         (project_id, item_id, unit))
        else:
            conn.execute('''INSERT INTO stock_consumption(project_id,item_id,unit,quantity) VALUES(?,?,?,?)
                            ON CONFLICT(project_id,item_id,unit) DO UPDATE SET quantity=excluded.quantity''',
                         (project_id, item_id, unit, quantity))
        return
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
        fail('not_found', '物品不存在')
    return item


def bump_project(conn, project_id):
    conn.execute('UPDATE projects SET version=version+1, updated_at=? WHERE id=?', (now(), project_id))


def record_movement(ctx, project_id, item_id, action, quantity, unit, disposition, before, after):
    return ctx.conn.execute('''INSERT INTO stock_movements(
        project_id,item_id,action,quantity,unit,disposition,before_json,after_json,reason,operation_id,created_at,actor)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''', (
            project_id, item_id, action, quantity, unit, disposition,
            json.dumps(before), json.dumps(after), ctx._audit_reason, ctx._operation_id, now(), ctx.actor)).lastrowid


def open_project(project, action):
    if project['status'] != 'open' and action in ('intend', 'reserve', 'checkout'):
        fail('project_closed', '项目已关闭，不能新增预留或领用；仍可释放、归还、消耗或撤销')


def perform_create(ctx, payload):
    conn, operation_id = ctx.conn, ctx._operation_id
    project_id = identifier(payload.get('id') or operation_id)
    name = payload.get('name')
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        fail('invalid', '请填写不超过 80 字的项目名称')
    goal = payload.get('goal') or ''
    if not isinstance(goal, str) or len(goal.strip()) > 500:
        fail('invalid', '项目目标过长')
    name, goal = name.strip(), goal.strip()

    if conn.execute('SELECT 1 FROM projects WHERE id=?', (project_id,)).fetchone():
        fail('project_exists', '项目已存在')
    conn.execute('INSERT INTO projects(id,name,goal,status,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                 (project_id, name, goal, 'open', now(), now()))
    movement_id = record_movement(ctx, project_id, None, 'create', None, None, None, {}, {})
    return operations.Result(dict(action='create', movement_id=movement_id, project=project_dict(project_row(conn, project_id))), status=201)


def perform_stock(ctx, project_id, payload):
    conn, operation_id = ctx.conn, ctx._operation_id
    action = payload.get('action')
    item_actions = {'intend', 'clear_intent', 'reserve', 'release', 'checkout', 'return', 'consume', 'undo'}
    if not isinstance(action, str) or action not in item_actions | {'close', 'reopen'}:
        fail('invalid', '不支持的库存动作')
    project_id = identifier(project_id)
    item_id = None
    if action in item_actions:
        item_id = identifier(payload.get('item_id'))

    project = project_row(conn, project_id)
    whole_version(payload.get('project_version'), '项目版本无效')
    operations._expect_version(project['version'], payload['project_version'], '项目已被修改，请重新查看',
                               strict=True, entity='project')
    open_project(project, action)
    if action == 'close':
        if project['status'] == 'closed':
            fail('project_closed', '项目已经关闭')
        conn.execute("UPDATE projects SET status='closed', version=version+1, updated_at=? WHERE id=?",
                     (now(), project_id))
        movement_id = record_movement(ctx, project_id, None, 'close', None, None, None,
                                      dict(status='open'), dict(status='closed'))
        return dict(action='close', movement_id=movement_id, project=project_dict(project_row(conn, project_id)))
    if action == 'reopen':
        if project['status'] == 'open':
            fail('invalid', '项目本来就是打开的')
        conn.execute("UPDATE projects SET status='open', version=version+1, updated_at=? WHERE id=?",
                     (now(), project_id))
        movement_id = record_movement(ctx, project_id, None, 'reopen', None, None, None,
                                      dict(status='closed'), dict(status='open'))
        return dict(action='reopen', movement_id=movement_id, project=project_dict(project_row(conn, project_id)))

    item = load_item(conn, item_id)
    whole_version(payload.get('item_version'), '物品版本无效')
    operations._expect_version(item['version'], payload['item_version'], '物品已被修改，请重新查看',
                               strict=True, entity='item')
    if 'unit' in payload and payload['unit'] not in (None, item['unit']):
        fail('unit_mismatch', '单位必须与物品一致，不能换算', unit=item['unit'])
    quantity = None
    disposition = None
    if action in ('reserve', 'release', 'checkout', 'return', 'consume'):
        quantity = positive_quantity(payload.get('quantity'))
    if action == 'intend' and payload.get('quantity') is not None:
        fail('invalid', '意向不记录数量')
    if action == 'checkout':
        disposition = payload.get('disposition')
        if disposition not in ('hold', 'consume'):
            fail('invalid', '领用需要 disposition=hold 或 consume')
    before = share_state(conn, project_id, item)
    if action == 'intend':
        status = on_hand_status(item)
        if status and status[0] == 'not_on_hand':
            fail(status[0], status[1], precision=item['precision'], condition=item['condition'])
        if before['intent']:
            fail('already_intended', '该项目已经标过这项意向')
        set_bucket(conn, project_id, item_id, 'intent', None, item['unit'])
    elif action == 'clear_intent':
        if not before['intent']:
            fail('not_found', '没有可清除的意向')
        conn.execute("DELETE FROM stock_commitments WHERE project_id=? AND item_id=? AND bucket='intent'",
                     (project_id, item_id))
    elif action == 'undo':
        undo_movement(ctx, project, item, payload, before)
    else:
        require_formal(item)
        change_stock(ctx, project, item, action, quantity, disposition, before)
    if action != 'undo':
        # Undo writes its own movement after restoring state. Other actions snapshot the result here.
        item = load_item(conn, item_id)
        after = share_state(conn, project_id, item)
        movement_id = record_movement(ctx, project_id, item_id, action, quantity, item['unit'], disposition,
                                      before, after)
    else:
        movement_id = conn.execute(
            'SELECT id FROM stock_movements WHERE operation_id=?', (operation_id,)).fetchone()['id']
    bump_project(conn, project_id)
    fresh = load_item(conn, item_id)
    return dict(action=action, movement_id=movement_id, project=project_dict(project_row(conn, project_id)),
                availability=availability(conn, fresh))


def change_stock(ctx, project, item, action, quantity, disposition, before):
    """Apply one exact-quantity movement. Checkout cannot spend another project's reservation."""
    conn = ctx.conn
    project_id, item_id = project['id'], item['id']
    if action == 'reserve':
        free = Decimal(str(item['quantity'])) - bucket_sum(conn, item_id, 'reserved')
        if Decimal(str(quantity)) > free:
            fail('insufficient_available', '可用量不足', available=float(free), requested=quantity)
        set_bucket(conn, project_id, item_id, 'reserved', add(before['reserved'], quantity), item['unit'])
    elif action == 'release':
        if quantity > before['reserved']:
            fail('insufficient_reserved', '预留量不足', reserved=before['reserved'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'reserved', subtract(before['reserved'], quantity), item['unit'])
    elif action == 'checkout':
        own_reserved = Decimal(str(before['reserved']))
        others = bucket_sum(conn, item_id, 'reserved') - own_reserved
        limit = Decimal(str(item['quantity'])) - others
        if Decimal(str(quantity)) > limit:
            fail('insufficient_available', '不能领用其他项目已预留的数量',
                 available=float(limit - own_reserved), reserved=before['reserved'], requested=quantity)
        released = min(quantity, before['reserved'])
        set_bucket(conn, project_id, item_id, 'reserved', subtract(before['reserved'], released), item['unit'])
        change_stock_quantity(ctx, item, subtract(item['quantity'], quantity))
        if disposition == 'hold':
            set_bucket(conn, project_id, item_id, 'held', add(before['held'], quantity), item['unit'])
        else:
            set_bucket(conn, project_id, item_id, 'consumed', add(before['consumed'], quantity), item['unit'])
    elif action == 'return':
        if quantity > before['held']:
            fail('insufficient_held', '项目占用不足，消耗掉的数量不能靠归还加回',
                 held=before['held'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'held', subtract(before['held'], quantity), item['unit'])
        change_stock_quantity(ctx, item, add(item['quantity'], quantity))
    elif action == 'consume':
        if quantity > before['held']:
            fail('insufficient_held', '只能把已经领用占用的数量记为消耗',
                 held=before['held'], requested=quantity)
        set_bucket(conn, project_id, item_id, 'held', subtract(before['held'], quantity), item['unit'])
        set_bucket(conn, project_id, item_id, 'consumed', add(before['consumed'], quantity), item['unit'])
    else:
        fail('invalid', '不支持的库存动作')


def undo_movement(ctx, project, item, payload, current):
    conn = ctx.conn
    movement_id = payload.get('movement_id')
    if type(movement_id) is not int or movement_id < 1:
        fail('invalid', '库存变动编号无效')
    movement = conn.execute('SELECT * FROM stock_movements WHERE id=?', (movement_id,)).fetchone()
    if not movement or movement['project_id'] != project['id'] or movement['item_id'] != item['id']:
        fail('not_found', '没有这条库存变动')
    if movement['action'] in ('create', 'close', 'reopen', 'undo'):
        fail('movement_not_reversible', '这条记录不能再用撤销动作反向执行')
    latest = conn.execute('SELECT id FROM stock_movements WHERE item_id=? ORDER BY id DESC LIMIT 1',
                          (item['id'],)).fetchone()
    if latest['id'] != movement['id']:
        fail('movement_not_reversible', '只能撤销该物品的最新一条库存变动')
    after = json.loads(movement['after_json'])
    if not same_state(current, after):
        fail('movement_not_reversible', '物品在这条变动之后又被修改，请用释放或归还')
    before = json.loads(movement['before_json'])
    reduces_on_hand = (before['quantity'] is not None and current['quantity'] is not None
                       and before['quantity'] < current['quantity'])
    if project['status'] == 'closed' and (before['reserved'] > current['reserved']
                                         or before['held'] > current['held']
                                         or reduces_on_hand
                                         or before['intent'] and not current['intent']):
        fail('project_closed', '请先重新打开项目，再撤销会增加预留或占用、减少现存量或恢复意向的变动')
    apply_buckets(conn, project['id'], item, before)
    change_stock_quantity(ctx, item, before['quantity'])
    fresh = load_item(conn, item['id'])
    restored = share_state(conn, project['id'], fresh)
    # Quantity changes advance the item version, so the restored share matches the
    # earlier snapshot on every field except that new version.
    if not same_state({**restored, 'version': before['version']}, before):
        fail('movement_not_reversible', '撤销后的数量与原来不一致')
    record_movement(ctx, project['id'], item['id'], 'undo', movement['quantity'], item['unit'],
                    movement['disposition'], current, share_state(conn, project['id'], fresh))


class CreateProject(Command):
    kind = 'project_create'
    fields = frozenset({'id', 'name', 'goal', 'reason'})

    def __init__(self, payload, *, target=None):
        super().__init__(payload, target=identifier(payload.get('id') or payload.get('operation_id')))
        self.payload['id'] = self.target

    def _execute(self, ctx):
        operations._reason(ctx, self.payload.get('reason'))
        return perform_create(ctx, self.payload)


class ProjectStock(Command):
    uuid_target = True
    kind = 'project_stock'
    fields = frozenset({'action', 'item_id', 'item_version', 'project_version', 'quantity',
                        'unit', 'disposition', 'movement_id', 'reason'})

    def _execute(self, ctx):
        operations._reason(ctx, self.payload.get('reason'))
        return perform_stock(ctx, self.target, self.payload)


def initialize(ctx):
    """Add project storage and upgrade old balances once, under one initialization lock."""
    conn = ctx.conn
    with immediate(conn):
        conn.execute('''CREATE TABLE IF NOT EXISTS projects(
            id TEXT PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL CHECK(status IN ('open','closed')),
            version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS stock_commitments(
            project_id TEXT NOT NULL REFERENCES projects(id), item_id TEXT NOT NULL REFERENCES items(id),
            bucket TEXT NOT NULL CHECK(bucket IN ('intent','reserved','held','consumed')),
            quantity REAL, unit TEXT NOT NULL, PRIMARY KEY(project_id,item_id,bucket),
            CHECK(quantity IS NULL OR quantity>0),
            CHECK((bucket='intent' AND quantity IS NULL) OR (bucket!='intent' AND quantity IS NOT NULL)))''')
        conn.execute('CREATE INDEX IF NOT EXISTS stock_commitments_item ON stock_commitments(item_id)')
        conn.execute('''CREATE TABLE IF NOT EXISTS stock_movements(
            id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            item_id TEXT REFERENCES items(id), action TEXT NOT NULL, quantity REAL, unit TEXT,
            disposition TEXT, before_json TEXT NOT NULL, after_json TEXT NOT NULL,
            reason TEXT NOT NULL, operation_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
            actor TEXT NOT NULL)''')
        conn.execute('CREATE INDEX IF NOT EXISTS stock_movements_item ON stock_movements(item_id,id)')
        conn.execute('''CREATE TABLE IF NOT EXISTS stock_consumption(
            project_id TEXT NOT NULL REFERENCES projects(id), item_id TEXT NOT NULL REFERENCES items(id),
            unit TEXT NOT NULL, quantity REAL NOT NULL CHECK(quantity>0), PRIMARY KEY(project_id,item_id,unit))''')
        conn.execute('CREATE INDEX IF NOT EXISTS stock_consumption_item ON stock_consumption(item_id)')
        conn.execute('CREATE TABLE IF NOT EXISTS project_schema(version INTEGER PRIMARY KEY)')
        initialize_stock(conn)
        if conn.execute('SELECT 1 FROM project_schema WHERE version=1').fetchone():
            return
        if 'actor' not in {row['name'] for row in conn.execute('PRAGMA table_info(stock_movements)')}:
            conn.execute("ALTER TABLE stock_movements ADD COLUMN actor TEXT NOT NULL DEFAULT 'web'")
            conn.execute("UPDATE stock_movements SET actor='mcp' WHERE reason LIKE '[agent] %'")
        conn.execute('''INSERT OR IGNORE INTO stock_consumption(project_id,item_id,unit,quantity)
                        SELECT project_id,item_id,unit,quantity FROM stock_commitments WHERE bucket='consumed' ''')
        conn.execute("DELETE FROM stock_commitments WHERE bucket='consumed'")
        backfill_stock_events(conn)
        operations._upgrade_project_audit(conn)
        conn.execute('INSERT INTO project_schema(version) VALUES(1)')
