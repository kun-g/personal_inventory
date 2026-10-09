"""Write-operation receipts and history (ADR-0002).

Callers run these inside `db.immediate(conn)`:

    digest = payload_digest(payload)
    previous = find_receipt(conn, op_id, kind, target, digest)
    if previous is not None:
        return previous              # replay: no new write
    ...write...
    record_history(conn, item_id, before, after, reason)
    save_receipt(conn, op_id, kind, target, digest, result)

Receipt kinds already stored (create, edit, batch_commit, agent_collect,
agent_commit, revert, recognition) must keep their names.
"""
import hashlib
import json

from inventory.errors import DomainError
from inventory.values import now


def payload_digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def find_receipt(conn, operation_id, kind, target, digest, *,
                 conflict='操作编号已用于其他修改', on_replay=None):
    """Return the stored result for a replay, None for a new operation.

    The same id with a different kind, target or payload is `operation_reused`.
    `on_replay` lets an adapter surface the replay (the web app sets a header).
    """
    previous = conn.execute('SELECT * FROM operations WHERE id=?', (operation_id,)).fetchone()
    if previous is None:
        return None
    if (previous['kind'], previous['item_id'], previous['payload_hash']) != (kind, target, digest):
        raise DomainError('operation_reused', conflict)
    if on_replay is not None:
        on_replay()
    return json.loads(previous['result'])


def save_receipt(conn, operation_id, kind, target, digest, result):
    conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                 (operation_id, kind, target, digest, json.dumps(result), now()))


def record_history(conn, item_id, before, after, reason):
    """`before` is None for a creation; both are public item dicts."""
    conn.execute('INSERT INTO history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
                 (item_id, json.dumps(before) if before is not None else None, json.dumps(after), reason, now()))
