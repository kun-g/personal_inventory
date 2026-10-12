"""Item purchase records and confirmed links. Stock quantity, place and condition stay untouched."""
import json
import uuid

from inventory.commands import Command
from inventory.errors import DomainError
from inventory.values import identifier, now
from inventory._operations_impl import Result, _expect_version, _reason
from .facts import (
    ARCHIVED_SOURCE, SPLIT_ORIGIN, STATUS_LABELS,
    apply_changes, empty_document, fact_source, keep_manual, present_document, project_document,
    status_label,
)
from .matching import link_block_reason
from .normalize import canonical, text
from .service import _history, get_reference, match_references


def _item(conn, item_id):
    item_id = identifier(item_id)
    row = conn.execute('SELECT id, name, model, quantity, precision, unit, location_id, condition, version FROM items WHERE id=?',
                       (item_id,)).fetchone()
    if row is None:
        raise DomainError('not_found', '物品不存在')
    return row


def _evidence(value):
    if value is None or value == '' or value == []:
        return []
    if isinstance(value, str):
        return [{'type': 'note', 'detail': text(value, required=True, limit=1000)}]
    if not isinstance(value, list) or len(value) > 20:
        raise DomainError('invalid', '关联证据必须是有限列表')
    rows = []
    for entry in value:
        if isinstance(entry, str):
            rows.append({'type': 'note', 'detail': text(entry, required=True, limit=1000)})
            continue
        if not isinstance(entry, dict):
            raise DomainError('invalid', '关联证据必须是说明或对象')
        rows.append({'type': text(entry.get('type') or 'note', limit=40),
                     'detail': text(entry.get('detail'), limit=1000)})
    return rows


def _record_row(conn, purchase_id):
    return conn.execute('SELECT * FROM item_purchases WHERE id=?', (purchase_id,)).fetchone()


def _link_row(conn, item_id, line_id):
    return conn.execute('SELECT * FROM item_purchase_links WHERE item_id=? AND line_id=?',
                        (item_id, line_id)).fetchone()


def _line_count(conn, order_id):
    return conn.execute('SELECT COUNT(*) FROM purchase_lines WHERE source_order_id=? AND active=1', (order_id,)).fetchone()[0]


def _other_confirmed(conn, line_id, item_id):
    return conn.execute('''SELECT COUNT(*) FROM item_purchase_links
        WHERE line_id=? AND item_id!=? AND status='confirmed' ''', (line_id, item_id)).fetchone()[0] > 0


def _snapshot_record(row):
    return {'document': json.loads(row['document']), 'line_id': row['line_id'],
            'active': bool(row['active']), 'version': row['version']}


def _snapshot_link(row):
    return {'line_id': row['line_id'], 'status': row['status'], 'reason': row['reason'],
            'evidence': json.loads(row['evidence']), 'source': row['source'], 'actor': row['actor'],
            'version': row['version']}


def _save_record(ctx, purchase_id, item_id, line_id, document, *, active, previous, reason):
    stamp = now()
    if previous is None:
        ctx.conn.execute('''INSERT INTO item_purchases(id,item_id,line_id,document,version,active,updated_at)
            VALUES(?,?,?,?,1,?,?)''', (purchase_id, item_id, line_id, canonical(document), int(active), stamp))
    else:
        ctx.conn.execute('''UPDATE item_purchases SET line_id=?,document=?,version=version+1,active=?,updated_at=?
            WHERE id=?''', (line_id, canonical(document), int(active), stamp, purchase_id))
    current = _record_row(ctx.conn, purchase_id)
    _history(ctx, 'item_purchase', purchase_id, _snapshot_record(previous) if previous else None,
             _snapshot_record(current), reason)
    return current


def _save_link(ctx, link_id, item_id, line_id, status, reason_text, evidence, source, previous, audit_reason):
    stamp = now()
    actor = ctx.actor
    if previous is None:
        ctx.conn.execute('''INSERT INTO item_purchase_links(
            id,item_id,line_id,status,reason,evidence,source,actor,version,updated_at)
            VALUES(?,?,?,?,?,?,?,?,1,?)''', (link_id, item_id, line_id, status, reason_text,
                                             canonical(evidence), source, actor, stamp))
    else:
        ctx.conn.execute('''UPDATE item_purchase_links
            SET line_id=?,status=?,reason=?,evidence=?,source=?,actor=?,version=version+1,updated_at=? WHERE id=?''',
                         (line_id, status, reason_text, canonical(evidence), source, actor, stamp, link_id))
    current = ctx.conn.execute('SELECT * FROM item_purchase_links WHERE id=?', (link_id,)).fetchone()
    _history(ctx, 'item_purchase_link', link_id, _snapshot_link(previous) if previous else None,
             _snapshot_link(current), audit_reason)
    return current


def _projection(conn, line_id, item_id):
    reference = get_reference(conn, line_id)
    ordered = (reference.get('quantity') or {}).get('ordered')
    document = project_document(reference['source'], reference, line_count=_line_count(conn, reference['source_order_id']),
                                ordered_quantity=ordered, other_confirmed=_other_confirmed(conn, line_id, item_id))
    return reference, document


def _materialize(ctx, item_id, line_id, *, reason, preserve_manual, reactivate):
    reference, projected = _projection(ctx.conn, line_id, item_id)
    existing = ctx.conn.execute('SELECT * FROM item_purchases WHERE item_id=? AND line_id=?',
                                (item_id, line_id)).fetchone()
    if existing is None and not reactivate:
        return None
    current = json.loads(existing['document']) if existing else None
    document = keep_manual(current, projected) if preserve_manual else projected
    active = True if existing is None or reactivate or existing['active'] else False
    if existing and json.loads(existing['document']) == document and bool(existing['active']) == active:
        return existing
    purchase_id = existing['id'] if existing else str(uuid.uuid5(uuid.UUID(ctx._operation_id), item_id + ':' + line_id))
    if existing is None and ctx.conn.execute('SELECT 1 FROM item_purchases WHERE id=?', (purchase_id,)).fetchone():
        raise DomainError('id_taken', '购买记录编号已使用')
    return _save_record(ctx, purchase_id, item_id, line_id, document, active=active, previous=existing, reason=reason)


def _deactivate(ctx, item_id, line_id, reason):
    existing = ctx.conn.execute('SELECT * FROM item_purchases WHERE item_id=? AND line_id=? AND active=1',
                                (item_id, line_id)).fetchone()
    if existing is None:
        return None
    return _save_record(ctx, existing['id'], item_id, line_id, json.loads(existing['document']),
                        active=False, previous=existing, reason=reason)


def _retarget_records(ctx, line_id, reason, *, reactivate_item_id=None):
    """Reproject every confirmed item. Only reactivate_item_id may leave the inactive state."""
    rows = ctx.conn.execute("SELECT * FROM item_purchase_links WHERE line_id=? AND status='confirmed'", (line_id,))
    for link in rows:
        _materialize(ctx, link['item_id'], line_id, reason=reason, preserve_manual=True,
                     reactivate=link['item_id'] == reactivate_item_id)


def refresh_imported_lines(ctx, line_ids):
    """Re-import refreshes order-sourced facts and does not revive a record the user revoked."""
    for line_id in line_ids:
        _retarget_records(ctx, line_id, ctx._audit_reason or '导入购买参考资料')


def _present_record(row):
    document = json.loads(row['document'])
    return {'id': row['id'], 'item_id': row['item_id'], 'line_id': row['line_id'],
            'active': bool(row['active']), 'version': row['version'], 'updated_at': row['updated_at'],
            'document': document, 'display': present_document(document)}


def _present_link(conn, row):
    line = conn.execute('SELECT active, source_order_id FROM purchase_lines WHERE id=?', (row['line_id'],)).fetchone()
    archived = bool(line) and not line['active']
    return {'id': row['id'], 'item_id': row['item_id'], 'line_id': row['line_id'],
            'order_id': line['source_order_id'] if line else None,
            'status': row['status'], 'status_label': status_label(row['status'], row['actor']),
            'reason': row['reason'], 'evidence': json.loads(row['evidence']), 'source': row['source'],
            'actor': row['actor'],
            'version': row['version'], 'updated_at': row['updated_at'],
            'source_archived': archived, 'source_note': ARCHIVED_SOURCE if archived else None}


def _history_rows(conn, ids):
    found = []
    for entity_id in ids:
        rows = conn.execute('''SELECT id, entity_kind, entity_id, before_json, after_json, actor, reason, operation_id, created_at
            FROM purchase_reference_history WHERE entity_id=? AND entity_kind IN ('item_purchase','item_purchase_link')
            ORDER BY id DESC''', (entity_id,))
        found.extend(rows)
    found.sort(key=lambda row: row['id'], reverse=True)
    return [{'id': row['id'], 'entity_kind': row['entity_kind'], 'entity_id': row['entity_id'],
             'before': json.loads(row['before_json']) if row['before_json'] else None,
             'after': json.loads(row['after_json']), 'actor': row['actor'], 'reason': row['reason'],
             'operation_id': row['operation_id'], 'created_at': row['created_at']} for row in found]


def _split_origin(conn, item_id):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_transfers'").fetchone():
        return None
    row = conn.execute('SELECT source_id FROM stock_transfers WHERE target_id=? ORDER BY created_at DESC LIMIT 1',
                       (item_id,)).fetchone()
    if row is None:
        return None
    return {'source_item_id': row['source_id'], 'copied_amounts': False, 'note': SPLIT_ORIGIN}


def item_purchases(conn, item_id):
    item = _item(conn, item_id)
    records = [_present_record(row) for row in conn.execute(
        'SELECT * FROM item_purchases WHERE item_id=? ORDER BY updated_at, id', (item['id'],))]
    links = [_present_link(conn, row) for row in conn.execute(
        'SELECT * FROM item_purchase_links WHERE item_id=? ORDER BY updated_at, id', (item['id'],))]
    linked = {row['line_id'] for row in links}
    clues = {key: item[key] for key in ('name', 'model') if item[key]}
    matched = match_references(conn, clues, limit=5) if clues else {'candidates': [], 'excluded': []}
    suggestions = []
    for candidate in matched['candidates']:
        if candidate['reference_id'] in linked:
            continue
        suggestions.append({**candidate, 'status': 'candidate', 'status_label': STATUS_LABELS['candidate'], 'stored': False})
    excluded = [{**candidate, 'stored': False} for candidate in matched.get('excluded', [])
                if candidate['reference_id'] not in linked]
    history_ids = [row['id'] for row in records] + [row['id'] for row in links]
    return {'item_id': item['id'], 'item_version': item['version'], 'quantity': item['quantity'],
            'location_id': item['location_id'], 'condition': item['condition'],
            'records': records, 'links': links, 'suggestions': suggestions, 'excluded': excluded,
            'history': _history_rows(conn, history_ids), 'split_origin': _split_origin(conn, item['id'])}


def line_purchases(conn, line_id):
    reference = get_reference(conn, line_id)
    rows = conn.execute('''SELECT l.*, i.name AS item_name, i.quantity, i.location_id, i.condition
        FROM item_purchase_links l JOIN items i ON i.id=l.item_id WHERE l.line_id=? ORDER BY l.updated_at, l.id''',
                        (line_id,))
    return {'line_id': line_id, 'active': reference['active'],
            'source_note': None if reference['active'] else ARCHIVED_SOURCE,
            'platform': reference['source'].get('platform'), 'order_number': reference['source'].get('order_number'),
            'items': [{**_present_link(conn, row), 'item_name': row['item_name'], 'quantity': row['quantity'],
                       'location_id': row['location_id'], 'condition': row['condition']} for row in rows]}


class _ItemPurchaseCommand(Command):
    def __init__(self, payload, *, target=None):
        super().__init__(payload, target=target if target is not None else payload.get('item_id'))


class RecordItemPurchase(_ItemPurchaseCommand):
    fields = frozenset({'item_id', 'id', 'version', 'changes', 'reason'})
    kind = 'purchase.record'
    replay_status = 201

    def _execute(self, ctx):
        item = _item(ctx.conn, self.payload.get('item_id'))
        reason = _reason(ctx, self.payload.get('reason'))
        version = self.payload.get('version')
        _expect_version(0, version, '购买记录已更新，请重新查看', strict=True)
        purchase_id = self.payload.get('id') or ctx._operation_id
        purchase_id = identifier(purchase_id)
        if _record_row(ctx.conn, purchase_id):
            raise DomainError('id_taken', '购买记录编号已使用')
        document = apply_changes(empty_document(), self.payload.get('changes'), source=fact_source(ctx.actor))
        _save_record(ctx, purchase_id, item['id'], None, document, active=True, previous=None, reason=reason)
        return Result(item_purchases(ctx.conn, item['id']), status=201)


class UpdateItemPurchase(Command):
    fields = frozenset({'item_id', 'version', 'changes', 'reason'})
    kind = 'purchase.update'

    def _execute(self, ctx):
        item = _item(ctx.conn, self.payload.get('item_id'))
        reason = _reason(ctx, self.payload.get('reason'))
        purchase_id = identifier(self.target)
        current = _record_row(ctx.conn, purchase_id)
        if current is None or current['item_id'] != item['id']:
            raise DomainError('not_found', '购买记录不存在')
        _expect_version(current['version'], self.payload.get('version'), '购买记录已更新，请重新查看', strict=True)
        document = apply_changes(json.loads(current['document']), self.payload.get('changes'),
                                 source=fact_source(ctx.actor))
        _save_record(ctx, purchase_id, item['id'], current['line_id'], document,
                     active=bool(current['active']), previous=current, reason=reason)
        return item_purchases(ctx.conn, item['id'])


class RevertItemPurchase(Command):
    fields = frozenset({'item_id', 'version', 'history_id', 'reason'})
    kind = 'purchase.revert_record'

    def _execute(self, ctx):
        item = _item(ctx.conn, self.payload.get('item_id'))
        reason = _reason(ctx, self.payload.get('reason'))
        history_id = self.payload.get('history_id')
        if type(history_id) is not int or history_id < 1:
            raise DomainError('invalid', '历史编号无效')
        purchase_id = identifier(self.target)
        current = _record_row(ctx.conn, purchase_id)
        if current is None or current['item_id'] != item['id']:
            raise DomainError('not_found', '购买记录不存在')
        _expect_version(current['version'], self.payload.get('version'), '购买记录已更新，请重新查看', strict=True)
        history = ctx.conn.execute('''SELECT * FROM purchase_reference_history
            WHERE id=? AND entity_kind='item_purchase' AND entity_id=?''', (history_id, purchase_id)).fetchone()
        if history is None:
            raise DomainError('not_found', '没有这条购买信息历史')
        before = json.loads(history['before_json']) if history['before_json'] else None
        if before is None:
            restored_line, document, active = current['line_id'], json.loads(current['document']), False
        else:
            restored_line = before.get('line_id')
            document, active = before['document'], bool(before.get('active', True))
        link = _link_row(ctx.conn, item['id'], restored_line) if restored_line else None
        if active and link is not None and link['status'] in ('rejected', 'unlinked'):
            active = False
        _save_record(ctx, purchase_id, item['id'], restored_line, document,
                     active=active, previous=current, reason=reason)
        return item_purchases(ctx.conn, item['id'])


class DecidePurchaseLink(_ItemPurchaseCommand):
    fields = frozenset({'item_id', 'line_id', 'action', 'version', 'reason', 'evidence',
                        'replacement_line_id', 'source'})
    kind = 'purchase.link'

    def _execute(self, ctx):
        item = _item(ctx.conn, self.payload.get('item_id'))
        audit = _reason(ctx, self.payload.get('reason'))
        action = self.payload.get('action')
        if action not in ('confirm', 'reject', 'correct', 'unlink'):
            raise DomainError('invalid', '关联动作只能是确认、否定、纠错或解绑')
        line_id = self.payload.get('line_id')
        if not isinstance(line_id, str) or not line_id:
            raise DomainError('invalid', '缺少订单商品')
        reference = get_reference(ctx.conn, line_id)
        existing = _link_row(ctx.conn, item['id'], line_id)
        expected = 0 if existing is None else existing['version']
        _expect_version(expected, self.payload.get('version'), '购买关联已更新，请重新查看', strict=True)
        if action in ('correct', 'unlink') and existing is None:
            raise DomainError('not_found', '购买关联不存在')
        if action == 'confirm':
            blocked = link_block_reason(reference)
            if blocked:
                raise DomainError('invalid', blocked)
        source = self.payload.get('source') or 'manual'
        if source not in ('manual', 'match'):
            raise DomainError('invalid', '关联来源只能是人工或候选')
        if 'evidence' not in self.payload or self.payload.get('evidence') in (None, ''):
            evidence = json.loads(existing['evidence']) if existing else []
        else:
            evidence = _evidence(self.payload.get('evidence'))
        status = {'confirm': 'confirmed', 'reject': 'rejected', 'unlink': 'unlinked'}.get(action)
        target_line = line_id
        if action == 'correct':
            replacement = self.payload.get('replacement_line_id') or line_id
            if not isinstance(replacement, str) or not replacement:
                raise DomainError('invalid', '缺少纠错后的订单商品')
            if replacement != line_id:
                moved = get_reference(ctx.conn, replacement)
                blocked = link_block_reason(moved)
                if blocked:
                    raise DomainError('invalid', blocked)
                if _link_row(ctx.conn, item['id'], replacement):
                    raise DomainError('already_linked', '该物品已经关联这条订单商品')
                _deactivate(ctx, item['id'], line_id, audit)
                target_line = replacement
            status = 'confirmed' if existing['status'] == 'unlinked' else existing['status']
            source = existing['source']
        link_id = existing['id'] if existing else str(uuid.uuid5(uuid.UUID(ctx._operation_id), 'link:' + item['id'] + ':' + line_id))
        if existing is None and ctx.conn.execute('SELECT 1 FROM item_purchase_links WHERE id=?', (link_id,)).fetchone():
            raise DomainError('id_taken', '购买关联编号已使用')
        reason_text = text(self.payload.get('reason'), required=True, limit=500)
        _save_link(ctx, link_id, item['id'], target_line, status, reason_text, evidence, source, existing, audit)
        if status == 'confirmed':
            _retarget_records(ctx, target_line, audit, reactivate_item_id=item['id'])
        if action in ('reject', 'unlink'):
            _deactivate(ctx, item['id'], line_id, audit)
            _retarget_records(ctx, line_id, audit)
        elif action == 'correct' and target_line != line_id:
            _retarget_records(ctx, line_id, audit)
        return item_purchases(ctx.conn, item['id'])


def stock_facts(conn, item_id):
    """Read stock identity fields so a purchase write can prove it left them unchanged."""
    row = _item(conn, item_id)
    return {key: row[key] for key in ('quantity', 'location_id', 'condition', 'version')}
