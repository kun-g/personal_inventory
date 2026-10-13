"""Item writes and their validation. No adapter can write an unvalidated item.

transaction_item is a temporary compatibility shim for the original kernel API;
HTTP uses CreateItem/UpdateItem and CLI uses NormalizeCategory through apply.
"""
import json
from inventory.items.attribute_schema import ITEM_TYPE, AttributesInvalid, accept_extraction, adopted_document
from inventory.items.attributes import set_attributes
from decimal import Decimal

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.context import Context
from inventory.errors import NOT_FOUND_MESSAGE, DomainError
from inventory.values import identifier, now, text, photo_id as validate_photo_id
from inventory.quantities import quantity_value, subtract
from inventory.items.completion import bound_assessments
from inventory.items.prompt import PHOTO_PROMPT

ITEM_FIELDS = frozenset(('name', 'location_id', 'quantity', 'precision', 'unit', 'category',
                         'model', 'condition', 'identity', 'notes', 'photos'))
USAGE_LABELS = {'often': '常用', 'sometimes': '偶尔', 'rare': '很少', 'unused': '没用过'}
USAGE_CODES = {code: code for code in USAGE_LABELS}
USAGE_CODES.update({label: code for code, label in USAGE_LABELS.items()})


def usage_code(value):
    """Stored frequency. None clears it. Callers omit the key to leave the column alone."""
    if value is None:
        return None
    if not isinstance(value, str) or value not in USAGE_CODES:
        raise DomainError('invalid', '使用频率无效')
    return USAGE_CODES[value]


def usage_label(code):
    return USAGE_LABELS.get(code)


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
    fields = dict(name=text(b.get('name', ''), 150) or '待识别物品', location_id=location,
                  quantity=quantity, precision=precision, unit=unit,
                  category=text(b.get('category', ''), 80), model=text(b.get('model', ''), 150),
                  condition=condition, identity=identity, notes=text(b.get('notes', ''), 5000),
                  photos=json.dumps(photos))
    # Absent key leaves the column alone, so older clients do not clear a frequency.
    if 'usage_frequency' in b:
        fields['usage_frequency'] = usage_code(b.get('usage_frequency'))
    return fields


def require_location(conn, location_id):
    if not conn.execute('SELECT 1 FROM locations WHERE id=?', (location_id,)).fetchone():
        raise DomainError('location_missing', '请选择有效的存放位置')


def item_brief(conn, item_id):
    """Id and name for another domain's optional link, or None when the item does not exist."""
    row = conn.execute('SELECT id, name FROM items WHERE id=?', (item_id,)).fetchone()
    return {'id': row['id'], 'name': row['name']} if row else None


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
    if (before is not None and after['photos'] and
            set(after['photos']) - set(json.loads(before['photos'])) and ctx.enqueue_recognition is not None):
        ctx.enqueue_recognition(ctx.conn, item_id)
        ctx._notify('recognition')
    return after


def apply_item_changes(ctx, item, changes, *, reason):
    """Edit one item inside the caller's operation. No nested receipt."""
    payload = {**item, **changes}
    fields = validate_item(ctx, payload)
    before = ctx.conn.execute('SELECT * FROM items WHERE id=?', (item['id'],)).fetchone()
    if before is None:
        raise DomainError('not_found', '物品不存在')
    operations._expect_version(before['version'], item.get('version'), '记录已被修改，请重新打开后编辑')
    after = _write(ctx, before['id'], fields, before=before, reason=reason)
    history_id = ctx.conn.execute(
        'SELECT id FROM history WHERE item_id=? ORDER BY id DESC LIMIT 1', (item['id'],)).fetchone()['id']
    return after, history_id


def insert_item(ctx, item_id, payload, *, reason):
    """Create one item inside the caller's operation. No nested receipt."""
    fields = validate_item(ctx, payload)
    if ctx.conn.execute('SELECT 1 FROM items WHERE id=?', (item_id,)).fetchone():
        raise DomainError('id_taken', '该记录已经存在，请刷新查看')
    if not json.loads(fields['photos']):
        raise DomainError('invalid', '请先添加一张照片', details={'field': 'photos'})
    return _write(ctx, item_id, fields, reason=reason)


def create_candidate(ctx, row, batch_photos, *, reason):
    """Internal composition in a batch operation; owns item insertion and audit."""
    fields = validate_candidate(ctx, row, batch_photos)
    return _write(ctx, row['id'], fields, reason=reason)


def parse_attribute_selection(raw):
    """Normalize an explicit adoption. Absent or empty selections write nothing."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {ITEM_TYPE, 'parameters', 'capabilities', 'adopted_by'}:
        raise DomainError('invalid', '属性采用的格式无效')
    item_type = raw.get(ITEM_TYPE, '')
    parameters = raw.get('parameters', {})
    capabilities = raw.get('capabilities', [])
    if item_type is None:
        item_type = ''
    if not isinstance(item_type, str) or len(item_type.strip()) > 32:
        raise DomainError('invalid', '物品类型无效')
    if not isinstance(parameters, dict) or not isinstance(capabilities, list):
        raise DomainError('invalid', '属性采用的格式无效')
    if (len(parameters) > 24 or len(capabilities) > 12 or
            any(not isinstance(key, str) or not isinstance(value, str) or len(value) > 120
                for key, value in parameters.items()) or
            any(not isinstance(name, str) or len(name) > 120 for name in capabilities)):
        raise DomainError('invalid', '属性采用的格式无效')
    cleaned = {
        ITEM_TYPE: item_type.strip(),
        'parameters': {key: value.strip() for key, value in parameters.items() if value.strip()},
        'capabilities': [name.strip() for name in capabilities if isinstance(name, str) and name.strip()],
    }
    if not cleaned[ITEM_TYPE] and not cleaned['parameters'] and not cleaned['capabilities']:
        return None
    return cleaned


def seal_attribute_selection(actor, selection):
    """Remember that a person adopted these fields. An agent cannot create that record."""
    if selection is None:
        return None
    if actor == 'mcp':
        raise DomainError('invalid', '代理不能代为采用属性')
    return {**selection, 'adopted_by': 'web'}


def adopt_candidate_attributes(ctx, row, *, reason):
    """Write attributes the reviewer adopted, in the batch transaction."""
    selection = row.get('attribute_selection')
    if not selection:
        return None
    try:
        document = adopted_document(row['category'], row.get('attributes'), selection, row.get('model') or '')
    except AttributesInvalid as exc:
        raise _adoption_error(row, str(exc)) from None
    if document is None:
        return None
    try:
        return set_attributes(
            ctx, row['id'], {'document': document, 'version': 0}, reason=reason,
            user_adoption=selection.get('adopted_by') == 'web')
    except DomainError as exc:
        if exc.code != 'invalid':
            raise
        raise _adoption_error(row, exc.message) from None


def _adoption_error(row, message):
    name = row.get('name') or '这条候选'
    return DomainError('invalid', f'「{name}」的属性没有写入：{message}',
                       details={'candidate_id': row['id'], 'name': name})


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
    fields = ITEM_FIELDS | {'id', 'version', 'reason', 'usage_frequency'}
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
        assert_item_revert(conn, current, history)
        if history['before_json'] is None:
            if history['actor'] != 'mcp':
                raise DomainError('invalid', '仅支持撤销 agent 新建记录；其他记录请编辑状态')
            restored = {**item_dict(current), 'condition': 'disposed'}
        else:
            restored = json.loads(history['before_json'])
        suffix = f' (revert #{history_id})'
        after = _write(ctx, item_id, validate_item(ctx, restored), before=current,
                       reason=reason[:250 - len(suffix)] + suffix)
        # Older imported snapshots can lack versions; restore their fields but
        # never invent ancestry that could authorize a later composite undo.
        restored_version = restored.get('version')
        if history['before_json'] is not None and type(restored_version) is int:
            from inventory.items.reversals import record
            record(ctx, item_id, 'item', after['version'], restored_version)
        return after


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


def _record_stock_history(ctx, item_id, before, after, kind):
    history_id = operations._record_history(ctx, item_id, before, after, ctx._audit_reason)
    ctx.conn.execute('INSERT INTO stock_item_events(item_id,version,history_id,operation_id,actor,kind) VALUES(?,?,?,?,?,?)',
                     (item_id, after['version'], history_id, ctx._operation_id, ctx.actor, kind))


def change_stock_quantity(ctx, item, quantity, *, kind):
    if item['quantity'] == quantity:
        return item
    try:
        quantity_value(quantity)
    except ValueError:
        raise DomainError('invalid_quantity', '变动后的数量超出有效范围')
    conn = ctx.conn
    before = item_dict(item)
    conn.execute('UPDATE items SET quantity=?, updated_at=?, version=version+1 WHERE id=?',
                 (quantity, now(), item['id']))
    after_row = conn.execute('SELECT * FROM items WHERE id=?', (item['id'],)).fetchone()
    _record_stock_history(ctx, item['id'], before, item_dict(after_row), kind)
    return after_row


def assert_item_revert(conn, current, history):
    """Field snapshots cannot reverse one side of a stock movement, even after settlement."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_item_events'").fetchone():
        return
    before = json.loads(history['before_json']) if history['before_json'] else None
    from inventory.items.reversals import active_events, restorations
    events = {row['version']: row['history_id'] for row in conn.execute(
        'SELECT version,history_id FROM stock_item_events WHERE item_id=?', (current['id'],))}
    links = restorations(conn, current['id'], 'item')
    previous = before.get('version', 0) if before else 0
    if (history['id'] in events.values() or
            active_events(current['version'], links, events) != active_events(previous, links, events)):
        raise DomainError('stock_committed', '这条历史跨过库存移动或候选合并，请整次撤销合并；盘点或移回库存请另记操作')


class MoveStock(Command):
    """Split exact stock into a new share in another physical location."""
    uuid_target = True
    kind = 'item.move'
    fields = frozenset({'version', 'quantity', 'location_id', 'target_item_id', 'reason'})

    def _execute(self, ctx):
        operations._reason(ctx, self.payload.get('reason'))
        conn, payload = ctx.conn, self.payload
        source = conn.execute('SELECT * FROM items WHERE id=?', (self.target,)).fetchone()
        if source is None:
            raise DomainError('not_found', '物品不存在')
        operations._expect_version(source['version'], payload.get('version'), '物品已被修改，请重新查看',
                                   strict=True, entity='item')
        if source['condition'] in ('disposed', 'incoming'):
            raise DomainError('not_on_hand', '已处理或待到货的物品不能移动份额')
        if source['precision'] != 'exact':
            raise DomainError('quantity_unconfirmed', '请先确认精确数量再移动份额')
        try:
            quantity = quantity_value(payload.get('quantity'))
            if quantity <= 0:
                raise ValueError()
        except ValueError:
            raise DomainError('invalid', '请填写有效的正数数量') from None
        try:
            quantity_value(source['quantity'])
        except ValueError:
            raise DomainError('invalid_quantity', '现存数量无效，请重新盘点') from None
        # Decimal comparison is exact and performs no subtraction or context rounding.
        if Decimal(str(quantity)) > Decimal(str(source['quantity'])):
            raise DomainError('insufficient_available', '移动数量不能超过现存量',
                              details={'available': source['quantity']})
        location_id = identifier(payload.get('location_id'))
        require_location(conn, location_id)
        location = conn.execute('SELECT * FROM locations WHERE id=?', (location_id,)).fetchone()
        if location['archived']:
            raise DomainError('location_archived', '请选择未归档的目标位置')
        if location_id == source['location_id']:
            raise DomainError('same_location', '请选择不同的目标位置')
        target_id = identifier(payload.get('target_item_id') or ctx._operation_id)
        if conn.execute('SELECT 1 FROM items WHERE id=?', (target_id,)).fetchone():
            raise DomainError('item_exists', '目标份额编号已存在')
        target = dict(source)
        target.update(id=target_id, location_id=location_id, quantity=quantity, version=1,
                      source=None, created_at=now(), updated_at=now())
        # inventory-sql: allow-dynamic items -- target keys copied from the fixed items schema
        conn.execute(f'INSERT INTO items({",".join(target)}) VALUES({",".join("?" for _ in target)})',
                     tuple(target.values()))
        _record_stock_history(ctx, target_id, None, item_dict(target), 'item.move')
        fresh = change_stock_quantity(ctx, source, subtract(source['quantity'], quantity), kind='item.move')
        conn.execute('''INSERT INTO stock_transfers(operation_id,source_id,target_id,quantity,unit,actor,reason,created_at)
                        VALUES(?,?,?,?,?,?,?,?)''',
                     (ctx._operation_id, source['id'], target_id, quantity, source['unit'], ctx.actor, ctx._audit_reason, now()))
        return dict(source=item_dict(fresh), target=item_dict(target))


def candidate_duplicates(conn, candidate, photo_directory=None):
    from inventory.items.duplicates import matches
    return matches(conn, candidate, photo_directory)


def candidate_merge_plan(conn, candidate, item_id, photo_directory=None):
    from inventory.items.merging import plan
    return plan(conn, candidate, item_id, photo_directory)


def merge_candidate(ctx, candidate, payload, *, reason):
    from inventory.items.merging import merge
    return merge(ctx, candidate, payload, reason=reason)


def revert_candidate_merge(ctx, record, *, reason):
    from inventory.items.merging import revert
    return revert(ctx, record, reason=reason)


def _overlap(query, field):
    """Query contained in the field, the same direction as search_items name/model filters."""
    query = (query or '').strip()
    field = (field or '').strip()
    if len(query) < 2 or len(field) < 2:
        return 0
    left, right = query.casefold(), field.casefold()
    if left == right:
        return 2
    if left in right:
        return 1
    return 0


def find_similar_items(conn, name='', model='', limit=3):
    """Closest stock rows for a live hint.

    Name and model use the one-way casefold containment of MCP search_items.
    Notes are not searched. Model matches rank above name matches.
    There is no vector index. At most `limit` rows.
    """
    from inventory.locations.service import path_labels
    name = (name or '').strip()
    model = (model or '').strip()
    if limit < 1 or (len(name) < 2 and len(model) < 2):
        return []
    label = path_labels(conn)
    ranked = []
    for row in conn.execute('SELECT * FROM items'):
        item = item_dict(row)
        model_score = _overlap(model, item['model'])
        name_score = _overlap(name, item['name'])
        points = model_score * 2 + name_score
        if points:
            ranked.append((-points, item['name'].casefold(), item['id'], item))
    ranked.sort()
    found = []
    for _, _, _, item in ranked[:limit]:
        photo = item['photos'][0] if item['photos'] else None
        found.append({
            'id': item['id'],
            'name': item['name'],
            'location': label(item['location_id']),
            'thumbnail': '/photos/' + photo if photo else None,
        })
    return found
