"""The single write pipeline: lock, replay, validate, mutate, audit, commit, notify.

Public interface: apply(Context, a domain Command) -> Result. Receipt helpers
and audit/version mechanics are kernel internals, never adapter responsibilities.
Existing receipt kinds and raw-payload hashes remain readable.
"""
import hashlib
import json

from inventory.activity import event as activity_event
from inventory.commands import Command
from inventory.actors import reason_for_actor
from inventory.db import immediate
from inventory.errors import DomainError
from inventory.values import identifier, now, text

__all__ = ['apply']


class Result(dict):
    """Dict-compatible during migration; metadata never changes the HTTP JSON."""
    def __init__(self, value, *, replayed=False, status=200):
        super().__init__(value)
        self.replayed = replayed
        self.status = status

    @property
    def value(self):
        return dict(self)


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _find_receipt(conn, operation_id, command, digest):
    previous = conn.execute('SELECT * FROM operations WHERE id=?', (operation_id,)).fetchone()
    if previous is None:
        return None
    valid_hash = (previous['payload_hash'] == digest if previous['payload_hash'].startswith('v2:')
                  else previous['payload_hash'] == _digest(command._legacy_payload))
    if (previous['kind'], previous['item_id']) != (command.kind, command.target) or not valid_hash:
        raise DomainError('operation_reused', command.conflict)
    return Result(json.loads(previous['result']), replayed=True, status=command.replay_status)


def _save_receipt(ctx, operation_id, command, digest, result):
    ctx.conn.execute('INSERT INTO operations(id,kind,item_id,payload_hash,result,created_at,actor,reason) VALUES(?,?,?,?,?,?,?,?)',
                     (operation_id, command.kind, command.target, digest, json.dumps(result), now(), ctx.actor, ctx._audit_reason))


def _reason(ctx, value, *, default=None, message='请填写修改原因'):
    value = default if value is None and default is not None else value
    reason = text(value or '', 250)
    if not reason:
        raise DomainError('invalid', message, details={'field': 'reason'})
    # Keep the established visible prefix while actor is also stored structurally.
    ctx._audit_reason = text(reason_for_actor(reason, ctx.actor), 250)
    return ctx._audit_reason


def _expect_version(actual, expected, message, *, strict=False, code='version_conflict', entity=None):
    if (strict and type(expected) is not int) or expected != actual:
        details = {'current': actual}
        if entity is not None:
            details['entity'] = entity
        raise DomainError(code, message, details=details)


def _record_history(ctx, target, before, after, reason, *, table='history', kind=None, version=None):
    # Adapters cannot choose a history table or format audit snapshots.
    if table not in ('history', 'location_history', 'showcase_history'):
        raise ValueError('unknown history table')
    ctx._audit_reason = reason
    key = 'location_id' if table == 'location_history' else 'item_id'
    fields = {key: target, 'before_json': json.dumps(before) if before is not None else None,
              'after_json': json.dumps(after) if after is not None else None,
              'reason': reason, 'created_at': now(), 'actor': ctx.actor, 'operation_id': ctx._operation_id}
    if table == 'location_history':
        fields.update(kind=kind, version=version)
    columns = ','.join(fields)
    # inventory-sql: allow-dynamic history,location_history,showcase_history -- table whitelist above; columns from the audit schema
    return ctx.conn.execute(f'INSERT INTO {table}({columns}) VALUES({",".join("?" for _ in fields)})',
                            tuple(fields.values())).lastrowid


def _visible(ctx, result):
    """Agents receive masked serials in the command result and in the stored receipt."""
    present = getattr(ctx, 'present', None)
    if present is None:
        return result
    masked = present(ctx.actor, result.value)
    if masked is result.value:
        return result
    return Result(masked, replayed=result.replayed, status=result.status)


def apply(ctx, command):
    """Execute a declared domain command atomically, or return its original receipt."""
    if not isinstance(command, Command) or command.kind is None:
        raise TypeError('apply requires a domain command')
    if ctx.actor not in ('web', 'mcp', 'cli', 'worker'):
        raise DomainError('invalid', '操作来源无效')
    operation_id = command.payload.get('operation_id')
    if operation_id is not None or command.required_operation:
        try:
            operation_id = identifier(operation_id)
        except DomainError:
            raise DomainError('invalid', '操作编号无效') from None
    receipted = command.receipted and operation_id is not None
    digest = 'v2:' + _digest(command._canonical_payload()) if receipted else None
    ctx._pending.clear()
    ctx._events.clear()
    ctx._operation_id = operation_id
    ctx._audit_reason = None
    try:
        with immediate(ctx.conn):
            previous = _find_receipt(ctx.conn, operation_id, command, digest) if receipted else None
            if previous is not None:
                return _visible(ctx, previous)
            result = command._execute(ctx)
            if not isinstance(result, Result):
                result = Result(result)
            result = _visible(ctx, result)
            if receipted:
                _save_receipt(ctx, operation_id, command, digest, result)
        # The file log follows the same rule as worker wakeups: commit first.
        for kind, fields in ctx._events:
            activity_event(ctx.data_dir, kind, **fields)
        for kind in ctx._pending:
            notify = ctx.notifications.get(kind)
            if notify is not None:
                notify()
            elif ctx.jobs is not None:
                ctx.jobs.notify(kind)
        return result
    finally:
        ctx._pending.clear()
        ctx._events.clear()
        ctx._operation_id = None
        ctx._audit_reason = None
