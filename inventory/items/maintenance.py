"""Legacy Obsidian import. Parsing and file reads remain in manage.py."""
import math
from pathlib import Path
import uuid

from inventory.commands import Command
from inventory.locations.service import ensure_import_location
from inventory.values import now


def preview_import(conn, notes):
    existing = sum(bool(conn.execute('SELECT 1 FROM items WHERE source=?', (path,)).fetchone())
                   for path, _, _ in notes)
    return {'found': len(notes), 'new': len(notes) - existing, 'existing': existing, 'applied': False}


class ImportNotes(Command):
    fields = frozenset(('notes',))
    kind = 'item.import'
    required_operation = False
    receipted = False  # Preserve legacy import semantics in this migration step.

    def _execute(self, ctx):
        notes, conn = self.payload['notes'], ctx.conn
        result = {'found': len(notes), 'new': 0, 'existing': 0, 'applied': True}
        unlocated = ensure_import_location(ctx)
        for source_key, raw, meta in notes:
            if conn.execute('SELECT 1 FROM items WHERE source=?', (source_key,)).fetchone():
                result['existing'] += 1
                continue
            result['new'] += 1
            loc_name = str(meta.get('存放位置') or '').strip()
            loc_id = ensure_import_location(ctx, loc_name) if loc_name else unlocated
            quantity, precision = None, 'unknown'
            try:
                if isinstance(meta.get('数量'), bool):
                    raise ValueError()
                quantity = float(meta.get('数量'))
                if not math.isfinite(quantity) or quantity < 0:
                    raise ValueError()
                precision = 'exact'
            except (TypeError, ValueError):
                quantity = None
            state = str(meta.get('状态') or '')
            condition = {'已处理/送人': 'disposed', '待发货': 'incoming'}.get(state, 'untested')
            item_id = str(uuid.uuid5(uuid.NAMESPACE_URL, source_key))
            conn.execute('''INSERT INTO items(id,name,location_id,quantity,precision,unit,category,model,condition,
                           identity,notes,photos,source,original,created_at,updated_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                         (item_id, Path(source_key).stem, loc_id, quantity, precision, '件', str(meta.get('类别') or ''),
                          str(meta.get('型号') or ''), condition, 'pending', str(meta.get('备注') or ''), '[]',
                          source_key, raw, now(), now()))
        return result
