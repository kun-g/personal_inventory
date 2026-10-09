"""Item writes and their validation. No adapter can write an unvalidated item.

transaction_item is a temporary compatibility shim for the original kernel API;
HTTP uses CreateItem/UpdateItem and CLI uses NormalizeCategory through apply.
"""
import json

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.actors import reason_for_actor
from inventory.context import Context
from inventory.errors import NOT_FOUND_MESSAGE, DomainError
from inventory.values import identifier, now, text, photo_id as validate_photo_id
from inventory.quantities import quantity_value

ITEM_FIELDS = frozenset(('name', 'location_id', 'quantity', 'precision', 'unit', 'category',
                         'model', 'condition', 'identity', 'notes', 'photos'))


def item_dict(row):
    value = dict(row)
    value['photos'] = json.loads(value['photos'])
    value.pop('original', None)
    return value


def validate_item(ctx, b):
    precision = b.get('precision', 'unknown')
    if precision not in ('exact', 'estimate', 'unknown'):
        raise DomainError('invalid', '数量精度无效')
    quantity = None
    if precision != 'unknown':
        try:
            quantity = quantity_value(b['quantity'])
        except (ValueError, TypeError, KeyError):
            raise DomainError('invalid', '请填写有效的非负数量') from None
    location = identifier(b.get('location_id'))
    require_location(ctx.conn, location)
    photos = b.get('photos', [])
    if not isinstance(photos, list) or len(photos) > 8:
        raise DomainError('invalid', '每条记录最多 8 张照片')
    for photo_id in photos:
        validate_photo_id(photo_id, message='照片尚未上传完成')
        if ctx.photo_exists is None or not ctx.photo_exists(photo_id):
            raise DomainError('invalid', '照片尚未上传完成')
        if ctx.require_user_photo is None:
            raise RuntimeError('photo origin validation is required')
        ctx.require_user_photo(photo_id)
    condition = b.get('condition', 'untested')
    identity = b.get('identity', 'pending')
    if condition not in ('untested', 'usable', 'broken', 'disposed', 'incoming') or identity not in ('pending', 'confirmed'):
        raise DomainError('invalid', '物品状态无效')
    unit = text(b.get('unit', '件'), 20)
    if not unit:
        raise DomainError('invalid', '请填写单位')
    return dict(name=text(b.get('name', ''), 150) or '待识别物品', location_id=location,
                quantity=quantity, precision=precision, unit=unit,
                category=text(b.get('category', ''), 80), model=text(b.get('model', ''), 150),
                condition=condition, identity=identity, notes=text(b.get('notes', ''), 5000), photos=json.dumps(photos))


def require_location(conn, location_id):
    if not conn.execute('SELECT 1 FROM locations WHERE id=?', (location_id,)).fetchone():
        raise DomainError('location_missing', '请选择有效的存放位置')


def _write(ctx, item_id, fields, *, before=None, reason):
    conn = ctx.conn
    if 'location_id' in fields:
        require_location(conn, fields['location_id'])
    if before is None:
        names = ','.join(fields)
        # inventory-sql: allow-dynamic items -- validated ITEM_FIELDS only; values remain bound parameters
        conn.execute(f'INSERT INTO items(id,{names},created_at,updated_at) VALUES(?,{",".join("?" for _ in fields)},?,?)',
                     (item_id, *fields.values(), now(), now()))
    else:
        assignments = ','.join(f'{key}=?' for key in fields)
        # inventory-sql: allow-dynamic items -- validated ITEM_FIELDS only; values remain bound parameters
        conn.execute(f'UPDATE items SET {assignments},updated_at=?,version=version+1 WHERE id=?',
                     (*fields.values(), now(), item_id))
    after = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone())
    operations._record_history(ctx, item_id, item_dict(before) if before is not None else None, after, reason)
    return after


def create_candidate(ctx, row, batch_photos, *, reason):
    """Internal composition in a batch operation; owns item insertion and audit."""
    fields = validate_candidate(ctx, row, batch_photos)
    return _write(ctx, row['id'], fields, reason=reason)


def validate_candidate(ctx, row, batch_photos):
    fields = validate_item(ctx, row)
    photos = json.loads(fields['photos'])
    if not photos or not set(photos).issubset(batch_photos):
        raise DomainError('invalid', '候选需关联本批次照片')
    if ctx.conn.execute('SELECT 1 FROM items WHERE id=?', (row['id'],)).fetchone():
        raise DomainError('id_taken', '候选编号已使用')
    return fields


class CreateItem(Command):
    uuid_target = True
    fields = ITEM_FIELDS | {'id', 'reason'}
    kind = 'create'
    conflict = '该操作已经提交，请刷新查看记录'
    replay_status = 201
    reason_required = False

    def _execute(self, ctx):
        item_id = identifier(self.target)
        fields = validate_item(ctx, self.payload)
        if ctx.conn.execute('SELECT 1 FROM items WHERE id=?', (item_id,)).fetchone():
            raise DomainError('id_taken', '该记录已经存在，请刷新查看')
        if not json.loads(fields['photos']):
            raise DomainError('invalid', '请先添加一张照片', details={'field': 'photos'})
        reason = operations._reason(ctx, self.payload.get('reason') if self.reason_required else None,
                                    default=None if self.reason_required else '首次登记')
        after = _write(ctx, item_id, fields, reason=reason)
        if after['identity'] == 'pending' and ctx.enqueue_recognition is not None:
            ctx.enqueue_recognition(ctx.conn, item_id)
            ctx._notify('recognition')
        return operations.Result(after, status=201)


class AgentCreateItem(CreateItem):
    reason_required = True


class UpdateItem(Command):
    uuid_target = True
    fields = ITEM_FIELDS | {'id', 'version', 'reason'}
    kind = 'edit'
    conflict = CreateItem.conflict

    def _load_edit(self, ctx):
        item_id = identifier(self.target)
        before = ctx.conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if before is None:
            raise DomainError('not_found', NOT_FOUND_MESSAGE)
        operations._expect_version(before['version'], self.payload.get('version'), '记录已被修改，请重新打开后编辑')
        reason = operations._reason(ctx, self.payload.get('reason'))
        return before, reason

    def _execute(self, ctx):
        before, reason = self._load_edit(ctx)
        return _write(ctx, before['id'], validate_item(ctx, self.payload), before=before, reason=reason)


class NormalizeCategory(UpdateItem):
    fields = frozenset(('id', 'version', 'reason', 'category'))

    def _execute(self, ctx):
        before, reason = self._load_edit(ctx)
        return _write(ctx, before['id'], {'category': text(self.payload.get('category', ''), 80)}, before=before, reason=reason)


class RevertItem(Command):
    uuid_target = True
    fields = frozenset(('version', 'reason', 'history_id'))
    kind = 'revert'

    def _execute(self, ctx):
        conn, b = ctx.conn, self.payload
        item_id = identifier(self.target)
        reason = operations._reason(ctx, b.get('reason'))
        # The original revert endpoint always labelled its visible reason as agent.
        # Preserve that text contract; authorization uses the separately stored actor.
        reason = reason_for_actor(reason, 'mcp')
        history_id = b.get('history_id')
        if type(history_id) is not int or history_id < 1:
            raise DomainError('invalid', '历史编号无效')
        current = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if not current:
            raise DomainError('not_found', '物品不存在')
        operations._expect_version(current['version'], b.get('version'), '记录已被修改，请重新查看后撤销')
        history = conn.execute('SELECT * FROM history WHERE id=? AND item_id=?', (history_id, item_id)).fetchone()
        if not history:
            raise DomainError('not_found', '该物品没有这条历史')
        if history['before_json'] is None:
            if history['actor'] != 'mcp':
                raise DomainError('invalid', '仅支持撤销 agent 新建记录；其他记录请编辑状态')
            restored = {**item_dict(current), 'condition': 'disposed'}
        else:
            restored = json.loads(history['before_json'])
        suffix = f' (revert #{history_id})'
        return _write(ctx, item_id, validate_item(ctx, restored), before=current,
                      reason=reason[:250 - len(suffix)] + suffix)


class RequestRecognition(Command):
    uuid_target = True
    fields = frozenset(('reason', 'retry'))
    kind = 'recognition'
    replay_status = 200

    def _execute(self, ctx):
        operations._reason(ctx, self.payload.get('reason'))
        job = ctx.enqueue_recognition(ctx.conn, identifier(self.target), self.payload.get('retry', False))
        job.pop('photos', None)
        job['candidate'] = json.loads(job['candidate']) if job['candidate'] else None
        ctx._notify('recognition')
        return operations.Result(job, status=202)


class QueueRecognition(Command):
    fields = frozenset(('retry',))
    kind = 'recognition.request'
    required_operation = False

    def _execute(self, ctx):
        job = ctx.enqueue_recognition(ctx.conn, self.target, self.payload.get('retry', False))
        ctx._notify('recognition')
        return job


class _LegacyItem(UpdateItem):
    uuid_target = True
    fields = ITEM_FIELDS | {'id', 'reason', 'version'}
    conflict = CreateItem.conflict

    def _execute(self, ctx):
        item_id = identifier(self.target)
        if self.kind == 'edit':
            before, reason = self._load_edit(ctx)
        else:
            before = ctx.conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
            if before is not None:
                raise DomainError('id_taken', '该记录已经存在，请刷新查看')
            if not json.loads(self.validated['photos']):
                raise DomainError('invalid', '请先添加一张照片', details={'field': 'photos'})
            reason = operations._reason(ctx, self.creation_reason)
        if set(self.validated) - ITEM_FIELDS:
            raise DomainError('invalid', '物品字段无效')
        return _write(ctx, item_id, self.validated, before=before, reason=reason)


def transaction_item(conn, b, fields, editing=False, *, creation_reason='首次登记', on_replay=None):
    """Original prevalidated API retained for downstream branches; use commands in new code."""
    command = _LegacyItem(b)
    command.kind = 'edit' if editing else 'create'
    command.validated = fields
    command.creation_reason = creation_reason
    reason = b.get('reason') if editing else creation_reason
    actor = 'mcp' if isinstance(reason, str) and reason.startswith('[agent] ') else 'web'
    result = operations.apply(Context(conn, actor=actor), command)
    if result.replayed and on_replay is not None:
        on_replay()
    return result
