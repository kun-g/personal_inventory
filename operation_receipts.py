"""Shared transactional receipt matching and an additive HTTP replay signal."""
import json

from flask import abort, g, has_request_context

REPLAY_HEADER = 'X-Inventory-Replayed'


def replay(conn, operation_id, kind, item_id, digest, *, conflict='操作编号已用于其他修改'):
    previous = conn.execute('SELECT * FROM operations WHERE id=?', (operation_id,)).fetchone()
    if previous is None:
        return None
    if (previous['kind'], previous['item_id'], previous['payload_hash']) != (kind, item_id, digest):
        abort(409, conflict)
    if has_request_context():
        g.operation_replayed = True
    return json.loads(previous['result'])
