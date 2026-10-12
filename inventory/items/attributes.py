"""Attribute document writes. HTTP and MCP only construct these commands.

The stored operation result is the masked document just written, its version
and the new history id. It does not embed the growing history list. A replay
therefore cannot recover a serial that the caller did not already reveal.
"""
import json

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.errors import DomainError
from inventory.values import now
from inventory.items.attribute_schema import empty_document


def _item(conn, item_id):
    row = conn.execute(
        'SELECT id, name, model, category, location_id, condition, identity FROM items WHERE id=?',
        (item_id,)).fetchone()
    if row is None:
        raise DomainError('not_found', '物品不存在')
    return row


def _stored(conn, item_id):
    row = conn.execute('SELECT document, version FROM item_attributes WHERE item_id=?', (item_id,)).fetchone()
    if not row:
        return empty_document(), 0
    return json.loads(row['document']), row['version']


def _record(conn, item_id, before, after, reason):
    before_json = None if before is None else json.dumps(before, ensure_ascii=False, sort_keys=True)
    after_json = None if after is None else json.dumps(after, ensure_ascii=False, sort_keys=True)
    return conn.execute(
        'INSERT INTO attribute_history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
        (item_id, before_json, after_json, reason, now())).lastrowid


def _present(item, document, version, history_id=None):
    from inventory.items.attribute_schema import gap_report, mask_document
    payload = {
        'item_id': item['id'],
        'name': item['name'],
        'model': item['model'],
        'category': item['category'],
        'location_id': item['location_id'],
        'condition': item['condition'],
        'identity': item['identity'],
        'version': version,
        'document': mask_document(document),
        **gap_report(item['category'], document),
    }
    if history_id is not None:
        payload['history_id'] = history_id
    return payload


def _same_fact(left, right):
    return all((left or {}).get(key) == (right or {}).get(key)
               for key in ('value', 'source', 'confidence', 'evidence'))


def _reject_agent_confirmation(actor, document, current):
    """An agent may keep a stored user/confirmed fact, but not add or change one."""
    if actor != 'mcp':
        return
    stored_capabilities = {fact.get('value'): fact for fact in (current or {}).get('capabilities') or []}
    stored_parameters = (current or {}).get('parameters') or {}
    for fact in document.get('capabilities') or []:
        if fact.get('source') == 'user' or fact.get('confidence') == 'confirmed':
            if not _same_fact(fact, stored_capabilities.get(fact.get('value'))):
                raise DomainError('invalid', '代理不能把属性标成用户已确认')
    for key, fact in (document.get('parameters') or {}).items():
        if fact.get('source') == 'user' or fact.get('confidence') == 'confirmed':
            if not _same_fact(fact, stored_parameters.get(key)):
                raise DomainError('invalid', '代理不能把属性标成用户已确认')


class SetAttributes(Command):
    uuid_target = True
    fields = frozenset(('version', 'reason', 'document'))
    kind = 'attributes'
    conflict = '操作编号已用于其他修改'

    def _execute(self, ctx):
        return set_attributes(ctx, self.target, self.payload,
                              reason=operations._reason(ctx, self.payload.get('reason')))


def replace_document(ctx, item_id, document, version, reason):
    """Compose a replacement using the shared attribute validation and persistence."""
    return set_attributes(ctx, item_id, {'document': document, 'version': version},
                          reason=operations._reason(ctx, reason))


def set_attributes(ctx, item_id, payload, *, reason, user_adoption=False):
    from inventory.items.attribute_schema import AttributesInvalid
    version = payload.get('version')
    if type(version) is not int or version < 0:
        raise DomainError('invalid', '版本号无效')
    item = _item(ctx.conn, item_id)
    current, current_version = _stored(ctx.conn, item_id)
    operations._expect_version(current_version, version, '属性已被修改，请重新查看', strict=True)
    try:
        from inventory.items.attribute_schema import keep_masked_originals, normalize_document
        document = keep_masked_originals(
            normalize_document(item['category'], payload.get('document'), item['model'], stored=current), current)
    except AttributesInvalid as exc:
        raise DomainError('invalid', str(exc)) from None
    if not user_adoption:
        _reject_agent_confirmation(ctx.actor, document, current)
    history_id = _record(ctx.conn, item_id, None if current_version == 0 else current, document, reason)
    stored = json.dumps(document, ensure_ascii=False, sort_keys=True)
    stamp = now()
    if current_version == 0:
        ctx.conn.execute(
            'INSERT INTO item_attributes(item_id,document,version,updated_at) VALUES(?,?,?,?)',
            (item_id, stored, 1, stamp))
        new_version = 1
    else:
        updated = ctx.conn.execute(
            'UPDATE item_attributes SET document=?, version=?, updated_at=? WHERE item_id=? AND version=?',
            (stored, current_version + 1, stamp, item_id, current_version))
        if updated.rowcount != 1:
            raise DomainError('version_conflict', '属性已被修改，请重新查看', details={'current': current_version})
        new_version = current_version + 1
    return _present(item, document, new_version, history_id)


class RevertAttributes(Command):
    uuid_target = True
    fields = frozenset(('version', 'reason', 'history_id'))
    kind = 'attributes_revert'
    conflict = '操作编号已用于其他修改'

    def _execute(self, ctx):
        return revert_attributes(ctx, self.target, self.payload,
                                 reason=operations._reason(ctx, self.payload.get('reason')), check_composite=True)


def revert_attributes(ctx, item_id, payload, *, reason, check_composite=False):
    version = payload.get('version')
    history_id = payload.get('history_id')
    if type(version) is not int or version < 1 or type(history_id) is not int or history_id < 1:
        raise DomainError('invalid', '版本号或历史编号无效')
    item = _item(ctx.conn, item_id)
    current, current_version = _stored(ctx.conn, item_id)
    operations._expect_version(current_version, version, '属性已被修改，请重新查看', strict=True)
    history = ctx.conn.execute(
        'SELECT * FROM attribute_history WHERE id=? AND item_id=?', (history_id, item_id)).fetchone()
    if not history:
        raise DomainError('not_found', '该物品没有这条属性历史')
    # Attribute versions increase once per history entry, including clears/undo.
    restored_version = current_version - ctx.conn.execute(
        'SELECT COUNT(*) FROM attribute_history WHERE item_id=? AND id>=?', (item_id, history_id)).fetchone()[0]
    if check_composite:
        assert_attribute_revert(ctx, item_id, history_id, current_version, restored_version)
    # Restore the recorded document, including an empty one. Deleting the row
    # would reuse version 1 and make the clear itself unrestorable.
    restored = json.loads(history['before_json']) if history['before_json'] else empty_document()
    if not isinstance(restored, dict):
        restored = empty_document()
    new_id = _record(ctx.conn, item_id, current, restored, reason)
    stored = json.dumps(restored, ensure_ascii=False, sort_keys=True)
    updated = ctx.conn.execute(
        'UPDATE item_attributes SET document=?, version=?, updated_at=? WHERE item_id=? AND version=?',
        (stored, version + 1, now(), item_id, version))
    if updated.rowcount != 1:
        raise DomainError('version_conflict', '属性已被修改，请重新查看', details={'current': current_version})
    from inventory.items.reversals import record
    record(ctx, item_id, 'attributes', version + 1, restored_version)
    return {**_present(item, restored, version + 1, new_id), 'reverted_history_id': history_id}


def assert_attribute_revert(ctx, item_id, history_id, current_version, restored_version):
    """The item domain guards snapshots; the batch domain supplies merge boundaries."""
    from inventory.items.reversals import active_events, restorations
    if ctx.merge_attribute_history is None:
        raise RuntimeError('merge attribute history query is required')
    protected = set(ctx.merge_attribute_history(ctx.conn, item_id))
    history = [row[0] for row in ctx.conn.execute(
        'SELECT id FROM attribute_history WHERE item_id=? ORDER BY id', (item_id,))]
    # Preserve the offset for older snapshots whose initial attribute history is incomplete.
    offset = current_version - len(history)
    events = {offset + index + 1 for index, value in enumerate(history) if value in protected}
    links = restorations(ctx.conn, item_id, 'attributes')
    if history_id in protected or active_events(current_version, links, events) != active_events(restored_version, links, events):
        raise DomainError('stock_committed', '这条属性历史跨过候选合并，请撤销整次合并')


def preview_attribute_types(conn):
    """List type suggestions for stored attribute documents. This never writes."""
    from inventory.items.attribute_schema import ITEM_TYPE, suggest_item_type
    suggestions = []
    rows = conn.execute('''SELECT i.id, i.name, i.model, i.category, a.document
        FROM item_attributes a JOIN items i ON i.id = a.item_id ORDER BY i.created_at''')
    for row in rows:
        document = json.loads(row['document']) if row['document'] else {}
        if not isinstance(document, dict) or document.get(ITEM_TYPE):
            continue
        suggested = suggest_item_type(row['category'], name=row['name'], model=row['model'] or '', document=document)
        if not suggested:
            continue
        suggestions.append({
            'item_id': row['id'], 'name': row['name'], 'category': row['category'], ITEM_TYPE: suggested,
        })
    return {'applied': False, 'suggestions': suggestions}
