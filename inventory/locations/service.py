"""Location mutations, tombstone versions and safe deletion under operations.apply."""
import json
import uuid

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.errors import DomainError, NOT_FOUND_MESSAGE
from inventory.values import identifier, text, now
from inventory.db import immediate
from inventory.migrations.audit import migrate
UNLOCATED = str(uuid.uuid5(uuid.NAMESPACE_URL, 'inventory:unlocated'))
# This is the established built-in location ID; keep existing QR labels valid.
CARRY = '3e25f294-1d31-4aeb-b681-3ddd217f9e5e'
SYSTEM_TYPES = {UNLOCATED: 'unlocated', CARRY: 'carry'}


def is_system_location(location):
    return location['id'] in SYSTEM_TYPES


def get(conn, loc_id):
    row = conn.execute('SELECT * FROM locations WHERE id=?', (loc_id,)).fetchone()
    return dict(row) if row else None

def _record(ctx, loc_id, kind, before, after, version, reason):
    return operations._record_history(ctx, loc_id, before, after, reason,
                                      table='location_history', kind=kind, version=version)

def initialize(ctx, logger):
    conn = ctx.conn
    with immediate(conn):
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(locations)')}
        for name, definition in [('version', 'INTEGER NOT NULL DEFAULT 1'),
                                 ('archived', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('is_system', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('system_type', 'TEXT')]:
            if name not in columns:
                # inventory-sql: allow-dynamic locations -- fixed startup column definitions
                conn.execute(f'ALTER TABLE locations ADD COLUMN {name} {definition}')
        # No FK: a deleted location must retain its audit trail and restoration snapshot.
        conn.execute('''CREATE TABLE IF NOT EXISTS location_history(
            id INTEGER PRIMARY KEY, location_id TEXT NOT NULL, kind TEXT NOT NULL,
            before_json TEXT, after_json TEXT, version INTEGER NOT NULL,
            reason TEXT NOT NULL, created_at TEXT NOT NULL)''')
        conn.execute('CREATE INDEX IF NOT EXISTS location_history_location ON location_history(location_id,id)')
        migrate(conn, tables=('history', 'location_history'))
        # Discard the old heuristic flags; identity comes only from these two fixed IDs.
        conn.execute('UPDATE locations SET is_system=0,system_type=NULL WHERE id NOT IN (?,?)', (UNLOCATED, CARRY))
        for loc_id, code, name in [(UNLOCATED, 'UNLOCATED', '未定位'), (CARRY, 'CARRY', '随身 / 在用')]:
            system_type = SYSTEM_TYPES[loc_id]
            conn.execute('UPDATE locations SET is_system=1,system_type=? WHERE id=?', (system_type, loc_id))
            before = get(conn, loc_id)
            if before:
                if before['archived']:
                    conn.execute('UPDATE locations SET archived=0,version=version+1 WHERE id=?', (loc_id,))
                    after = get(conn, loc_id)
                    _record(ctx, loc_id, 'system_unarchive', before, after, after['version'], '启动时恢复系统位置可用状态')
            elif conn.execute('SELECT 1 FROM locations WHERE code=?', (code,)).fetchone():
                logger.warning('未创建内置%s位置：短编号 %s 已被普通位置占用；请改编号后重启，不自动合并', name, code)
            else:
                conn.execute('''INSERT INTO locations(id,code,name,created_at,is_system,system_type)
                    VALUES(?,?,?,?,1,?)''', (loc_id, code, name, now(), system_type))

def conflict(code, message, **details):
    raise DomainError(code, message, details=details)

def validate(conn, value):
    value = dict(value)
    value['name'] = text(value.get('name', ''), 80)
    value['code'] = text(value.get('code', ''), 30).upper()
    if not value['name'] or not value['code']:
        raise DomainError('invalid', '请填写位置名称和短编号')
    parent = value.get('parent_id')
    if parent is not None:
        parent = identifier(parent)
    seen = {value['id']}
    cursor = parent
    while cursor is not None:
        if cursor in seen:
            conflict('location_cycle', '上级位置不能是自己或自己的子位置')
        seen.add(cursor)
        ancestor = get(conn, cursor)
        if not ancestor:
            conflict('location_parent_missing', '上级位置不存在，请重新选择')
        cursor = ancestor['parent_id']
    value['parent_id'] = parent
    duplicate = conn.execute('SELECT id FROM locations WHERE code=? AND id<>?',
                             (value['code'], value['id'])).fetchone()
    if duplicate:
        conflict('location_code_conflict', '短编号已被其他位置使用')
    value['is_system'] = int(is_system_location(value))
    value['system_type'] = SYSTEM_TYPES.get(value['id'])
    return value

def blockers(conn, loc_id):
    # Candidate locations are JSON references; count each referring batch once.
    batches = conn.execute('''SELECT COUNT(*) FROM batches b WHERE b.location_id=? OR EXISTS
        (SELECT 1 FROM json_each(b.candidates) c WHERE json_extract(c.value,'$.location_id')=?) OR EXISTS
        (SELECT 1 FROM batch_feedback f, json_each(f.source) s WHERE f.batch_id=b.id
         AND json_extract(s.value,'$.location_id')=?) OR EXISTS
        (SELECT 1 FROM batch_feedback f, json_each(f.result) r WHERE f.batch_id=b.id
         AND json_extract(r.value,'$.location_id')=?)''',
        (loc_id, loc_id, loc_id, loc_id)).fetchone()[0]
    return dict(items=conn.execute('SELECT COUNT(*) FROM items WHERE location_id=?', (loc_id,)).fetchone()[0],
                children=conn.execute('SELECT COUNT(*) FROM locations WHERE parent_id=?', (loc_id,)).fetchone()[0],
                batches=batches,
                history=conn.execute('''SELECT COUNT(*) FROM history WHERE
                    json_extract(before_json,'$.location_id')=? OR json_extract(after_json,'$.location_id')=?''',
                    (loc_id, loc_id)).fetchone()[0],
                location_history=conn.execute('''SELECT COUNT(*) FROM location_history WHERE location_id<>? AND
                    (json_extract(before_json,'$.parent_id')=? OR json_extract(after_json,'$.parent_id')=?)''',
                    (loc_id, loc_id, loc_id)).fetchone()[0])

def ensure_import_location(ctx, name=''):
    """Resolve legacy import locations with the existing tombstone protection."""
    conn = ctx.conn
    if not name:
        conn.execute("INSERT OR IGNORE INTO locations(id,code,name,parent_id,created_at,is_system,system_type) VALUES(?,?,?,?,?,1,'unlocated')", (UNLOCATED, 'UNLOCATED', '未定位', None, now()))
        return UNLOCATED
    loc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'inventory:legacy-location:' + name))
    code = 'OLD-' + loc_id[:6].upper()
    if (not conn.execute('SELECT 1 FROM locations WHERE id=?', (loc_id,)).fetchone()
            and conn.execute('SELECT 1 FROM location_history WHERE location_id=?', (loc_id,)).fetchone()):
        raise ValueError(f'导入位置「{name}」已删除，请先通过位置历史恢复后重试')
    conn.execute('INSERT OR IGNORE INTO locations(id,code,name,parent_id,created_at) VALUES(?,?,?,?,?)', (loc_id, code, name, None, now()))
    return loc_id


class CreateLocation(Command):
    uuid_target = True
    fields = frozenset(('id', 'name', 'code', 'parent_id', 'reason'))
    kind = 'location.create'
    required_operation = False

    def _execute(self, ctx):
        b, conn = self.payload, ctx.conn
        if b.get('reason'):
            operations._reason(ctx, b['reason'])
        loc_id = identifier(self.target)
        if loc_id in SYSTEM_TYPES:
            raise DomainError('invalid', '系统位置编号保留，不能用于新建位置')
        name = text(b.get('name', ''), 80)
        code = text(b.get('code', ''), 30).upper()
        parent = b.get('parent_id') or None
        if not name or not code:
            raise DomainError('invalid', '请填写位置名称和短编号')
        if parent:
            parent = identifier(parent)
        if parent and not conn.execute('SELECT 1 FROM locations WHERE id=?', (parent,)).fetchone():
            raise DomainError('invalid', '上级位置不存在')
        existing = get(conn, loc_id)
        if existing:
            if (existing['name'], existing['code'], existing['parent_id']) != (name, code, parent):
                raise DomainError('id_taken', '位置编号已用于其他记录')
            return existing
        if conn.execute('SELECT 1 FROM location_history WHERE location_id=?', (loc_id,)).fetchone():
            raise DomainError('id_taken', '该位置曾被删除，请通过变更历史恢复或使用新编号')
        conn.execute('INSERT INTO locations(id,code,name,parent_id,created_at,is_system,system_type) VALUES(?,?,?,?,?,?,?)',
                     (loc_id, code, name, parent, now(), 0, None))
        return operations.Result(get(conn, loc_id), status=201)


class RenameLocation(Command):
    fields = frozenset(('name',))
    kind = 'location.rename'
    required_operation = False

    def _execute(self, ctx):
        name = text(self.payload.get('name', ''), 80)
        if not name:
            raise DomainError('invalid', '位置名称不能为空')
        before = get(ctx.conn, self.target)
        if not before:
            raise DomainError('not_found', NOT_FOUND_MESSAGE)
        ctx.conn.execute('UPDATE locations SET name=?,version=version+1,is_system=? WHERE id=?',
                         (name, int(is_system_location(before)), self.target))
        after = get(ctx.conn, self.target)
        _record(ctx, self.target, 'edit', before, after, after['version'], '修改位置名称')
        return {'ok': True}


class UpdateLocation(Command):
    uuid_target = True
    fields = frozenset(('version', 'reason', 'name', 'code', 'parent_id'))
    kind = 'location_edit'
    action = 'edit'

    def _execute(self, ctx):
        loc_id, b, conn, kind = identifier(self.target), self.payload, ctx.conn, self.action
        reason = operations._reason(ctx, b.get('reason'))
        if type(b.get('version')) is not int or b['version'] < 1:
            raise DomainError('invalid', '位置版本无效')
        before = get(conn, loc_id)
        if before:
            before['is_system'] = int(is_system_location(before))
        latest = conn.execute('SELECT * FROM location_history WHERE location_id=? ORDER BY id DESC LIMIT 1',
                              (loc_id,)).fetchone()
        current_version = before['version'] if before else (latest['version'] if latest else None)
        if before is None and (kind != 'revert' or latest is None):
            raise DomainError('not_found', '位置不存在')
        operations._expect_version(current_version, b['version'], '位置已被修改，请重新打开后编辑', code='location_version_conflict')
        version = current_version + 1
        if kind == 'delete':
            if is_system_location(before):
                conflict('system_location', '系统位置不能删除')
            counts = blockers(conn, loc_id)
            if any(counts.values()):
                labels = {'items': '物品', 'children': '子位置', 'batches': '批次', 'history': '物品历史',
                          'location_history': '位置历史'}
                reasons = [dict(kind=k, count=v) for k, v in counts.items() if v]
                conflict('location_not_empty', '位置不能删除：' + '、'.join(f'{labels[k]} {v}' for k, v in counts.items() if v) + '；可改用归档',
                         counts=counts, reasons=reasons)
            conn.execute('DELETE FROM locations WHERE id=?', (loc_id,))
            after = None
        else:
            if kind == 'edit':
                changes = {key: b[key] for key in ('name', 'code', 'parent_id') if key in b}
                if not changes:
                    raise DomainError('invalid', '请提供要修改的位置字段')
                after = {**before, **changes}
            elif kind == 'archive':
                if type(b.get('archived')) is not bool:
                    raise DomainError('invalid', 'archived 必须为布尔值')
                after = {**before, 'archived': int(b['archived'])}
            else:
                history_id = b.get('history_id')
                if type(history_id) is not int or history_id < 1:
                    raise DomainError('invalid', '历史编号无效')
                history = conn.execute('SELECT * FROM location_history WHERE id=? AND location_id=?',
                                       (history_id, loc_id)).fetchone()
                if not history or not history['before_json']:
                    raise DomainError('not_found', '该位置没有可撤销的这条历史')
                if before is None and history['id'] != latest['id']:
                    conflict('location_deleted', '请先撤销最近的删除，再撤销其他修改')
                after = json.loads(history['before_json'])
                suffix = f' (revert #{history_id})'
                reason = reason[:250 - len(suffix)] + suffix
            after = validate(conn, after)
            if is_system_location(after):
                if after['archived']:
                    conflict('system_location', '系统位置不能归档')
                if before and after['code'] != before['code']:
                    conflict('system_location', '系统位置不能修改短编号')
            after['version'] = version
            if before is None:
                conn.execute('''INSERT INTO locations(id,code,name,parent_id,created_at,version,archived,is_system,system_type)
                    VALUES(:id,:code,:name,:parent_id,:created_at,:version,:archived,:is_system,:system_type)''', after)
            else:
                conn.execute('''UPDATE locations SET code=:code,name=:name,parent_id=:parent_id,
                    version=:version,archived=:archived,is_system=:is_system,system_type=:system_type WHERE id=:id''', after)
            after = get(conn, loc_id)
        history_id = _record(ctx, loc_id, kind, before, after, version, reason)
        result = {**(after or dict(id=loc_id, deleted=True, version=version)), 'history_id': history_id}
        return result


class DeleteLocation(UpdateLocation):
    fields = frozenset(('version', 'reason'))
    kind = 'location_delete'
    action = 'delete'


class ArchiveLocation(UpdateLocation):
    fields = frozenset(('version', 'reason', 'archived'))
    kind = 'location_archive'
    action = 'archive'


class RevertLocation(UpdateLocation):
    fields = frozenset(('version', 'reason', 'history_id'))
    kind = 'location_revert'
    action = 'revert'
