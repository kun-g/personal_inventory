"""Create and edit one item under the shared version, receipt and history rules.

Field validation (`validate_item` in app.py) still lives in the web layer
because it checks photo files; it moves here with the photos domain.
"""
import json

from inventory import operations
from inventory.db import immediate
from inventory.errors import NOT_FOUND_MESSAGE, DomainError
from inventory.values import identifier, now, text


def item_dict(row):
    value = dict(row)
    value['photos'] = json.loads(value['photos'])
    value.pop('original', None)
    return value


def transaction_item(conn, b, fields, editing=False, *, creation_reason='首次登记', on_replay=None):
    """Persist validated fields with the shared version, operation and history rules."""
    item_id = identifier(b.get('id'))
    op_id = identifier(b.get('operation_id'))
    kind = 'edit' if editing else 'create'
    digest = operations.payload_digest(b)
    with immediate(conn):
        previous = operations.find_receipt(conn, op_id, kind, item_id, digest,
                                           conflict='该操作已经提交，请刷新查看记录', on_replay=on_replay)
        if previous is not None:
            return previous
        if 'location_id' in fields and not conn.execute(
                'SELECT 1 FROM locations WHERE id=?', (fields['location_id'],)).fetchone():
            raise DomainError('location_missing', '请选择有效的存放位置')
        before = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if editing:
            if not before:
                raise DomainError('not_found', NOT_FOUND_MESSAGE)
            if b.get('version') != before['version']:
                raise DomainError('version_conflict', '记录已被修改，请重新打开后编辑',
                                  details={'current': before['version']})
            reason = text(b.get('reason', ''), 250)
            if not reason:
                raise DomainError('invalid', '请填写修改原因', details={'field': 'reason'})
            assignments = ','.join(f'{key}=?' for key in fields)
            conn.execute(f'UPDATE items SET {assignments}, updated_at=?,version=version+1 WHERE id=?',
                         (*fields.values(), now(), item_id))
        else:
            if before:
                raise DomainError('id_taken', '该记录已经存在，请刷新查看')
            if not json.loads(fields['photos']):
                raise DomainError('invalid', '请先添加一张照片', details={'field': 'photos'})
            names = ','.join(fields)
            placeholders = ','.join('?' for _ in fields)
            conn.execute(f'INSERT INTO items(id,{names},created_at,updated_at) VALUES(?,{placeholders},?,?)',
                         (item_id, *fields.values(), now(), now()))
            reason = creation_reason
        after = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone())
        operations.record_history(conn, item_id, item_dict(before) if before else None, after, reason)
        operations.save_receipt(conn, op_id, kind, item_id, digest, after)
    return after
