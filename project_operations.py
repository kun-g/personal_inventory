"""Temporary ADR-0002 adapter until PR #22 lands; delete when using inventory.operations.

The Context/Command/Result and apply(ctx, command) contracts match PR #22. Only
project commands use this adapter. Domain handlers never manage transactions.
"""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json

from flask import abort


@dataclass
class Context:
    conn: object
    actor: str = 'web'
    _operation_id: str | None = None
    _audit_reason: str | None = None


class Command:
    fields = frozenset()
    kind = None
    replay_status = 200

    def __init__(self, payload, *, target=None):
        self._legacy_payload = deepcopy(payload)
        self.payload = {key: deepcopy(value) for key, value in payload.items()
                        if key in self.fields or key == 'operation_id'}
        self.target = target if target is not None else self.payload.get('id')

    def _canonical_payload(self):
        return {key: value for key, value in self.payload.items() if key != 'operation_id'}


class Result(dict):
    def __init__(self, value, *, replayed=False, status=200):
        super().__init__(value)
        self.replayed, self.status = replayed, status

    @property
    def value(self):
        return dict(self)


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def apply(ctx, command):
    """Lock, replay, validate, execute and persist an immutable result atomically."""
    from app import identifier, now
    if not isinstance(command, Command) or command.kind is None:
        raise TypeError('apply requires a domain command')
    if ctx.actor not in ('web', 'mcp', 'cli', 'worker'):
        abort(400, '操作来源无效')
    operation_id = identifier(command.payload.get('operation_id'))
    digest = 'v2:' + _digest(command._canonical_payload())
    ctx._operation_id = operation_id
    try:
        with ctx.conn:
            ctx.conn.execute('BEGIN IMMEDIATE')
            previous = ctx.conn.execute('SELECT * FROM operations WHERE id=?', (operation_id,)).fetchone()
            if previous:
                value = json.loads(previous['result'])
                legacy = not previous['payload_hash'].startswith('v2:')
                target = command.target
                if legacy and command.kind == 'project_stock':
                    target = command.payload.get('item_id') or target
                    if value.get('project', {}).get('id') != command.target:
                        abort(409, '操作编号已用于其他项目')
                if (previous['kind'], previous['item_id'], previous['payload_hash']) != (
                        command.kind, target, _digest(command._legacy_payload) if legacy else digest):
                    abort(409, '操作编号已用于其他修改')
                return Result(value, replayed=True, status=command.replay_status)
            reason = command.payload.get('reason')
            if not isinstance(reason, str) or not reason.strip():
                abort(400, '请填写修改原因')
            reason = reason.strip()
            if ctx.actor == 'mcp' and not reason.startswith('[agent] '):
                reason = '[agent] ' + reason
            if len(reason) > 250:
                abort(400, '修改原因过长')
            ctx._audit_reason = reason
            result = command._execute(ctx)
            if not isinstance(result, Result):
                result = Result(result)
            ctx.conn.execute('INSERT INTO operations(id,kind,item_id,payload_hash,result,created_at) VALUES(?,?,?,?,?,?)',
                             (operation_id, command.kind, command.target, digest, json.dumps(result), now()))
        return result
    finally:
        ctx._operation_id = ctx._audit_reason = None
