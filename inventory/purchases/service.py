"""Public import, correction and read API. Writes run through operations.apply."""
from copy import deepcopy
import hashlib
import json

from categories import category_values
from inventory.commands import Command
from inventory.errors import DomainError
from inventory.values import now
from inventory._operations_impl import _expect_version, _reason
from .evidence import EVIDENCE_DIR, stored_evidence_paths
from .normalize import canonical, normalize_report, string_map, text


def _digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _history(ctx, kind, key, before, after, reason):
    ctx.conn.execute('''INSERT INTO purchase_reference_history
        (entity_kind,entity_id,before_json,after_json,actor,reason,operation_id,created_at)
        VALUES(?,?,?,?,?,?,?,?)''', (kind, key, canonical(before) if before is not None else None,
        canonical(after), ctx.actor, reason, ctx._operation_id, now()))


def _plan(conn, report, evidence_root, *, data_dir=None, copy_evidence=False):
    bundle = normalize_report(report, evidence_root)
    missing, skipped = [], []
    if data_dir is not None:
        from .evidence import relocate_bundle
        missing, skipped = relocate_bundle(data_dir, evidence_root, bundle, copy=copy_evidence)
    stored_orders = {r['id']: dict(r) for r in conn.execute('SELECT * FROM purchase_orders')} if conn else {}
    stored_lines = {r['id']: dict(r) for r in conn.execute('SELECT * FROM purchase_lines')} if conn else {}
    changes = []
    counts = {k: 0 for k in ('orders_added', 'orders_updated', 'orders_unchanged',
                           'lines_added', 'lines_updated', 'lines_unchanged', 'lines_retired')}
    # A list-only snapshot cannot retire or replace previously captured details.
    downgraded = {s['id'] for s in bundle['orders'] if s['id'] in stored_orders
                  and json.loads(stored_orders[s['id']]['document']).get('capture_status') == 'detail'
                  and s.get('capture_status') != 'detail'}
    for kind, rows, previous in [('orders', bundle['orders'], stored_orders), ('lines', bundle['lines'], stored_lines)]:
        for doc in rows:
            if (doc['id'] if kind == 'orders' else doc['source_order_id']) in downgraded:
                counts[kind + '_unchanged'] += 1
                continue
            key, digest = doc['id'], _digest(doc)
            old = previous.get(key)
            if kind == 'lines' and old:
                old_doc = json.loads(old['document'])
                if old_doc.get('sku') and doc.get('sku') and old_doc['sku'] != doc['sku']:
                    raise DomainError('integrity_conflict', '同一商品条目标识出现不同 SKU，需要先核对来源', details={'id': key})
            action = 'added' if not old else 'updated' if old['digest'] != digest or old.get('active') == 0 else 'unchanged'
            counts[kind + '_' + action] += 1
            if action != 'unchanged':
                changes.append((kind, doc, digest, old))
    included = {s['id'] for s in bundle['orders']} - downgraded
    incoming = {s['id'] for s in bundle['lines']}
    retired = [r for k, r in stored_lines.items() if r['active'] and r['source_order_id'] in included and k not in incoming]
    counts['lines_retired'] = len(retired)
    return counts, changes, retired, missing, skipped


def preview_import(conn, report, *, evidence_root, data_dir=None):
    """No connections, migrations or files are created by preview."""
    counts, _, _, missing, skipped = _plan(conn, report, evidence_root, data_dir=data_dir, copy_evidence=False)
    return dict(counts, applied=False, evidence_missing=missing, evidence_skipped=skipped)


class ImportReferences(Command):
    fields = frozenset(('report', 'evidence_root'))
    kind = 'purchase.import'
    required_operation = False

    def _execute(self, ctx):
        counts, changes, retired, missing, skipped = _plan(
            ctx.conn, self.payload.get('report'), self.payload.get('evidence_root'),
            data_dir=ctx.data_dir, copy_evidence=ctx.data_dir is not None)
        reason = _reason(ctx, None, default='导入购买参考资料')
        for kind, doc, digest, old in changes:
            before = dict(old) if old else None
            if kind == 'orders':
                ctx.conn.execute('''INSERT INTO purchase_orders(id,platform,order_number,document,digest,updated_at)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    document=excluded.document,digest=excluded.digest,updated_at=excluded.updated_at''',
                    (doc['id'], doc['platform'], doc['order_number'], canonical(doc), digest, now()))
            else:
                ctx.conn.execute('''INSERT INTO purchase_lines(id,source_order_id,document,digest,updated_at)
                    VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET document=excluded.document,
                    digest=excluded.digest,active=1,version=purchase_lines.version+1,updated_at=excluded.updated_at''',
                    (doc['id'], doc['source_order_id'], canonical(doc), digest, now()))
            _history(ctx, kind, doc['id'], before, doc, reason)
        for row in retired:
            ctx.conn.execute('UPDATE purchase_lines SET active=0,version=version+1,updated_at=? WHERE id=?', (now(), row['id']))
            _history(ctx, 'lines', row['id'], row, {'active': False}, reason)
        from .links import refresh_imported_lines
        line_ids = [doc['id'] for kind, doc, _, _ in changes if kind == 'lines']
        for order_id in {doc['id'] for kind, doc, _, _ in changes if kind == 'orders'}:
            for (line_id,) in ctx.conn.execute('SELECT id FROM purchase_lines WHERE source_order_id=? AND active=1', (order_id,)):
                if line_id not in line_ids:
                    line_ids.append(line_id)
        refresh_imported_lines(ctx, line_ids)
        return dict(counts, applied=True, evidence_missing=missing, evidence_skipped=skipped)


class CorrectReference(Command):
    fields = frozenset(('id', 'version', 'changes', 'reason'))
    kind = 'purchase.correct'

    def _execute(self, ctx):
        row = ctx.conn.execute('SELECT * FROM purchase_lines WHERE id=?', (self.target,)).fetchone()
        if row is None:
            raise DomainError('not_found', '购买商品记录不存在')
        _expect_version(row['version'], self.payload.get('version'), '购买参考资料已更新，请重新核对', strict=True)
        changes = self.payload.get('changes')
        allowed = {'name', 'brand', 'model', 'category', 'selected_variant', 'properties'}
        if not isinstance(changes, dict) or not changes or set(changes) - allowed:
            raise DomainError('invalid', '只支持修正商品身份、分类和规格')
        reason = _reason(ctx, self.payload.get('reason'))
        corrections = json.loads(row['corrections'])
        for key, value in changes.items():
            if value is None:
                corrections.pop(key, None)  # Reset a correction to imported evidence.
                continue
            value = string_map(value) if key == 'properties' else text(value, limit=1000)
            if key == 'properties' and '商品编号' in value:
                raise DomainError('invalid', '平台商品编号属于来源身份，不能通过属性修正改写')
            if key == 'category' and value and value not in category_values():
                raise DomainError('invalid', '分类必须来自 taxonomy.json')
            corrections[key] = {'value': value, 'actor': ctx.actor, 'reason': reason, 'updated_at': now()}
        ctx.conn.execute('UPDATE purchase_lines SET corrections=?,version=version+1,updated_at=? WHERE id=?',
                        (canonical(corrections), now(), self.target))
        _history(ctx, 'correction', self.target, json.loads(row['corrections']), corrections, reason)
        return get_reference(ctx.conn, self.target)


def _view(row):
    data = json.loads(row['document'])
    original = deepcopy(data)
    corrections = json.loads(row['corrections'])
    for key, change in corrections.items():
        data[key] = ({**data[key], **deepcopy(change['value'])} if key == 'properties'
                     else deepcopy(change['value']))
    return dict(data, imported=original, corrections=corrections, version=row['version'],
                active=bool(row['active']), source=json.loads(row['source_document']))


def get_reference(conn, reference_id):
    row = conn.execute('''SELECT l.*,o.document AS source_document FROM purchase_lines l
        JOIN purchase_orders o ON o.id=l.source_order_id WHERE l.id=?''', (reference_id,)).fetchone()
    if row is None:
        raise DomainError('not_found', '购买商品记录不存在')
    return _view(row)


def match_references(conn, clues, *, limit=5):
    from .matching import match
    rows = conn.execute('''SELECT l.*,o.document AS source_document FROM purchase_lines l
        JOIN purchase_orders o ON o.id=l.source_order_id WHERE l.active=1 ORDER BY l.id''')
    return match((_view(row) for row in rows), clues, limit=limit)


def reference_stats(conn):
    return {'orders': conn.execute('SELECT COUNT(*) FROM purchase_orders').fetchone()[0],
            'active_lines': conn.execute('SELECT COUNT(*) FROM purchase_lines WHERE active=1').fetchone()[0],
            'retired_lines': conn.execute('SELECT COUNT(*) FROM purchase_lines WHERE active=0').fetchone()[0]}
