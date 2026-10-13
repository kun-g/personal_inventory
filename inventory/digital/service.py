"""Public API of digital holdings. Writes run through operations.apply; reads are projections.

Command results and receipts carry masked phone numbers; only an explicit web
read of a list or detail reveals them.
"""
from datetime import date, timedelta
import uuid

from inventory.commands import Command
from inventory.errors import DomainError
from inventory.values import identifier
from inventory._operations_impl import Result, _expect_version, _reason
from . import store
from .inbox import plan
from .reports import get_holding, list_holdings, risks, similar, summary, today, upcoming, view
from .rules import (FIELDS, anchor_tolerance, currency, cycle_months, day, invalid, load_config, money,
                    positive_int, record, text)

__all__ = ['CreateHolding', 'UpdateHolding', 'ChangeStatus', 'RecordCharge', 'ImportInbox',
           'list_holdings', 'get_holding', 'summary', 'upcoming', 'risks', 'similar', 'preview_import',
           'load_config', 'as_of_date', 'window', 'today']


def as_of_date(value):
    """Optional YYYY-MM-DD for reproducible reports; defaults to the server's local today."""
    parsed = day(value, 'as_of') if value else None
    return date.fromisoformat(parsed) if parsed else today()


def window(value, default, field, maximum=366):
    if value in (None, ''):
        return default
    return positive_int(value, field, maximum=maximum)


def _fields(holding):
    return {key: holding[key] for key in FIELDS}


def _after_charges(ctx, holding, added, reason):
    """Record charges on a holding; a newer charge date becomes the last charge.

    A stored next charge date on or before that charge is cleared, so the next
    date is inferred from the cycle anchor again. Fixed cycles also clear one
    within the anchor tolerance after it (paid a few days early); usage and
    one-time holdings are never inferred, so their saved date is kept.
    """
    fields = _fields(holding)
    latest = max(charge['charged_on'] for charge in added)
    if latest > (fields['last_charged_on'] or ''):
        fields['last_charged_on'] = latest
        paid = latest
        if cycle_months(fields) is not None:
            paid = (date.fromisoformat(latest) + timedelta(days=anchor_tolerance())).isoformat()
        if fields['next_charge_on'] and fields['next_charge_on'] <= paid:
            fields['next_charge_on'] = None
        store.update(ctx, holding, fields, charges=[charge['charged_on'] for charge in added])
    after = store.load(ctx.conn, holding['id'])
    store.history(ctx, holding['id'], holding, dict(after, charges_added=added), reason)
    return after


class CreateHolding(Command):
    fields = frozenset(FIELDS) | {'id', 'reason'}
    kind = 'digital.create'
    conflict = '该操作已经提交，请刷新查看记录'
    replay_status = 201

    def _execute(self, ctx):
        holding_id = identifier(self.target) if self.target is not None else str(uuid.uuid4())
        if store.load(ctx.conn, holding_id) is not None:
            raise DomainError('id_taken', '该记录已经存在，请刷新查看')
        holding = record({key: self.payload[key] for key in FIELDS if key in self.payload})
        store.check_links(ctx.conn, holding)
        reason = _reason(ctx, self.payload.get('reason'), default='新建数字家当')
        store.insert(ctx, holding_id, holding)
        after = store.load(ctx.conn, holding_id)
        store.history(ctx, holding_id, None, after, reason)
        return Result(view(after, today()), status=201)


class UpdateHolding(Command):
    """Partial changes. Status has its own command; phone changes merge into the stored phone.

    A line may get its number later, but a saved number is only ever replaced, never cleared.
    """
    fields = frozenset(('id', 'version', 'changes', 'reason'))
    kind = 'digital.update'

    def _execute(self, ctx):
        current = store.require(ctx.conn, self.target)
        _expect_version(current['version'], self.payload.get('version'), '这条记录已更新，请刷新后再改', strict=True)
        changes = self.payload.get('changes')
        if not isinstance(changes, dict) or not changes:
            raise invalid('changes 需要至少一个要改的字段', 'changes')
        if 'status' in changes:
            raise invalid('改状态请用状态接口，取消要写明用到哪天', 'status')
        reason = _reason(ctx, self.payload.get('reason'))
        fields = {**_fields(current), **changes}
        if isinstance(changes.get('phone'), dict) and current['phone']:
            fields['phone'] = {**current['phone'], **changes['phone']}
        holding = record(fields)
        if holding['kind'] == 'phone' and current['phone']:
            if 'phone' in changes and changes['phone'] is None:
                raise invalid('号码条目需要 phone；改成别的类型时才会去掉', 'phone')
            if current['phone']['number'] and not holding['phone']['number']:
                raise invalid('已经登记的号码不能清空；号码换了就填新号码', 'phone.number')
        store.check_links(ctx.conn, holding, current['id'])
        store.update(ctx, current, holding)
        after = store.load(ctx.conn, current['id'])
        store.history(ctx, current['id'], current, after, reason)
        return view(after, today())


class ChangeStatus(Command):
    """Cancelling keeps the record and states the last usable day; nothing is deleted.

    Going from cancelled back to active clears that last usable day unless the
    request gives ends_on, so a resumed holding is not reported as expired.
    """
    fields = frozenset(('id', 'version', 'status', 'ends_on', 'reason'))
    kind = 'digital.status'

    def _execute(self, ctx):
        current = store.require(ctx.conn, self.target)
        _expect_version(current['version'], self.payload.get('version'), '这条记录已更新，请刷新后再改', strict=True)
        if 'status' not in self.payload:
            raise invalid('请填写 status', 'status')
        reason = _reason(ctx, self.payload.get('reason'))
        fields = dict(_fields(current), status=self.payload['status'])
        if 'ends_on' in self.payload:
            fields['ends_on'] = self.payload['ends_on']
        holding = record(fields)
        if current['status'] == 'cancelled' and holding['status'] == 'active' and 'ends_on' not in self.payload:
            holding['ends_on'] = None
        store.update(ctx, current, holding)
        after = store.load(ctx.conn, current['id'])
        store.history(ctx, current['id'], current, after, reason)
        return view(after, today())


class RecordCharge(Command):
    fields = frozenset(('charge_id', 'charged_on', 'amount', 'currency', 'source', 'reason'))
    kind = 'digital.charge'
    conflict = '该操作已经提交，请刷新查看记录'
    replay_status = 201

    def _execute(self, ctx):
        holding = store.require(ctx.conn, self.target)
        charged_on = day(self.payload.get('charged_on'), 'charged_on')
        if charged_on is None:
            raise invalid('请填写扣费日期 charged_on', 'charged_on')
        charge = {'charged_on': charged_on, 'amount': money(self.payload.get('amount'), required=True),
                  'currency': currency(self.payload.get('currency') or holding['currency']),
                  'source': text(self.payload.get('source'), 'source', 200)}
        charge_id = identifier(self.payload['charge_id']) if self.payload.get('charge_id') else None
        reason = _reason(ctx, self.payload.get('reason'), default='记一笔扣费')
        added = store.insert_charge(ctx, holding['id'], charge, charge_id=charge_id)
        after = _after_charges(ctx, holding, [added], reason)
        return Result({'charge': added, 'holding': view(after, today())}, status=201)


class ImportInbox(Command):
    """Create new inbox rows and add new charges; existing holdings are never overwritten."""
    fields = frozenset(('inbox',))
    kind = 'digital.import'

    def _execute(self, ctx):
        report, actions = plan(ctx.conn, self.payload.get('inbox'))
        reason = _reason(ctx, None, default='导入数字家当收件箱')
        for action in actions:
            if action[0] == 'create':
                _, holding_id, row = action
                store.check_links(ctx.conn, row['holding'])
                store.insert(ctx, holding_id, row['holding'], charges=[c['charged_on'] for c in row['charges']],
                             source=report['source'], source_id=row['source_id'], source_digest=row['digest'])
                after = store.load(ctx.conn, holding_id)
                store.history(ctx, holding_id, None, after, reason)
                charges = row['charges']
            else:
                _, holding_id, charges = action
                after = store.load(ctx.conn, holding_id)
            added = [store.insert_charge(ctx, holding_id, {key: c[key] for key in ('charged_on', 'amount', 'currency', 'source')},
                                         source_key=c['source_key']) for c in charges]
            if added:
                _after_charges(ctx, after, added, reason)
        return dict(report, applied=True)


def preview_import(conn, inbox, *, stored=True):
    """Same plan as the import; never writes, creates or migrates storage."""
    report, _ = plan(conn, inbox, stored=stored)
    return report
