"""Flask adapter for receipt replay; the rule itself is inventory.operations.find_receipt."""
from flask import g, has_request_context

from inventory.operations import find_receipt

REPLAY_HEADER = 'X-Inventory-Replayed'


def mark_replayed():
    """Additive HTTP signal: the after_request hook turns this into REPLAY_HEADER."""
    if has_request_context():
        g.operation_replayed = True


def replay(conn, operation_id, kind, item_id, digest, *, conflict='操作编号已用于其他修改'):
    return find_receipt(conn, operation_id, kind, item_id, digest, conflict=conflict, on_replay=mark_replayed)
