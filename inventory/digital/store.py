"""Rows for digital holdings. Only commands in this domain call the write helpers, inside apply."""
import json
import uuid

from inventory.errors import DomainError
from inventory.items.service import item_brief
from inventory.values import now
from .rules import FIELDS, cycle_anchor

# digital_phones.number is NOT NULL UNIQUE (migration 0008). A line whose number is not known yet keeps
# this per-holding placeholder there, so its carrier and payment are stored without a schema change.
# It never leaves this module: loaded holdings carry number None.
PENDING_NUMBER = 'pending:'


def _number(stored):
    return None if stored.startswith(PENDING_NUMBER) else stored


def _holding(row):
    holding = {key: row[key] for key in FIELDS if key not in ('group', 'evidence', 'phone')}
    holding.update(id=row['id'], group=row['group_code'], evidence=json.loads(row['evidence']),
                   cycle_anchor_on=row['cycle_anchor_on'], source=row['source'], source_id=row['source_id'],
                   source_digest=row['source_digest'],
                   version=row['version'],
                   created_at=row['created_at'], updated_at=row['updated_at'], phone=None)
    if row['phone_holding'] is not None:
        holding['phone'] = {'number': _number(row['number']), 'carrier': row['carrier'], 'purpose': row['purpose'],
                            'payment': row['payment'], 'last_topup_on': row['last_topup_on'],
                            'bound_accounts': json.loads(row['bound_accounts'])}
    return holding


def load(conn, holding_id):
    row = conn.execute('''SELECT h.*, p.number, p.carrier, p.purpose, p.payment, p.last_topup_on, p.bound_accounts,
        p.holding_id AS phone_holding FROM digital_holdings h LEFT JOIN digital_phones p ON p.holding_id=h.id
        WHERE h.id=?''', (holding_id,)).fetchone()
    return _holding(row) if row else None


def require(conn, holding_id):
    holding = load(conn, holding_id)
    if holding is None:
        raise DomainError('not_found', '数字家当记录不存在')
    return holding


def all_holdings(conn):
    return [_holding(row) for row in conn.execute('''SELECT h.*, p.number, p.carrier, p.purpose, p.payment,
        p.last_topup_on, p.bound_accounts, p.holding_id AS phone_holding FROM digital_holdings h
        LEFT JOIN digital_phones p ON p.holding_id=h.id ORDER BY h.created_at, h.id''')]


def charges(conn, holding_id):
    return [dict(row) for row in conn.execute(
        'SELECT id, charged_on, amount, currency, source, created_at FROM digital_charges '
        'WHERE holding_id=? ORDER BY charged_on DESC, created_at DESC', (holding_id,))]


def charge_exists(conn, holding_id, source_key):
    return conn.execute('SELECT 1 FROM digital_charges WHERE holding_id=? AND source_key=?',
                        (holding_id, source_key)).fetchone() is not None


def check_links(conn, holding, holding_id=None):
    """The optional physical item must exist; a phone number belongs to one holding.

    A line without a number yet never clashes with another.
    """
    if holding['item_id'] is not None and item_brief(conn, holding['item_id']) is None:
        raise DomainError('invalid', '关联的实物不存在', details={'field': 'item_id'})
    if holding['phone'] and holding['phone']['number']:
        owner = conn.execute('SELECT holding_id FROM digital_phones WHERE number=?',
                             (holding['phone']['number'],)).fetchone()
        if owner is not None and owner[0] != holding_id:
            raise DomainError('id_taken', '这个号码已经登记过', details={'field': 'phone.number', 'id': owner[0]})


def _columns(holding, anchor):
    return (anchor, holding['name'], holding['kind'], holding['group'], holding['amount'], holding['currency'],
            holding['cycle'], holding['cycle_years'], holding['quantity'], holding['last_charged_on'],
            holding['next_charge_on'], holding['channel'], holding['used_by'], holding['paid_by'],
            holding['status'], holding['ends_on'], holding['impact'], holding['notes'],
            json.dumps(holding['evidence'], ensure_ascii=False), holding['item_id'])


def _write_phone(ctx, holding_id, phone):
    ctx.conn.execute('DELETE FROM digital_phones WHERE holding_id=?', (holding_id,))
    if phone:
        ctx.conn.execute('''INSERT INTO digital_phones(holding_id,number,carrier,purpose,payment,last_topup_on,bound_accounts)
            VALUES(?,?,?,?,?,?,?)''', (holding_id, phone['number'] or PENDING_NUMBER + holding_id, phone['carrier'],
            phone['purpose'], phone['payment'], phone['last_topup_on'], json.dumps(phone['bound_accounts'], ensure_ascii=False)))


def insert(ctx, holding_id, holding, *, charges=(), source=None, source_id=None, source_digest=None):
    """source/source_id identify an inbox row; source_digest is that row as last imported.

    charges are the dates of charges imported with the row; with the saved dates
    they fix the cycle anchor.
    """
    stamp = now()
    ctx.conn.execute('''INSERT INTO digital_holdings(cycle_anchor_on,name,kind,group_code,amount,currency,cycle,
        cycle_years,quantity,last_charged_on,next_charge_on,channel,used_by,paid_by,status,ends_on,impact,notes,
        evidence,item_id,id,source,source_id,source_digest,version,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)''',
        (*_columns(holding, cycle_anchor(holding, charges=charges)), holding_id, source, source_id,
         source_digest, stamp, stamp))
    _write_phone(ctx, holding_id, holding['phone'])


def update(ctx, current, holding, *, charges=()):
    """Write a validated holding over current; the cycle anchor moves only by the rules in cycle_anchor."""
    anchor = cycle_anchor(holding, current['cycle_anchor_on'], charges)
    ctx.conn.execute('''UPDATE digital_holdings SET cycle_anchor_on=?,name=?,kind=?,group_code=?,amount=?,currency=?,
        cycle=?,cycle_years=?,quantity=?,last_charged_on=?,next_charge_on=?,channel=?,used_by=?,paid_by=?,status=?,
        ends_on=?,impact=?,notes=?,evidence=?,item_id=?,version=version+1,updated_at=? WHERE id=?''',
        (*_columns(holding, anchor), now(), current['id']))
    _write_phone(ctx, current['id'], holding['phone'])


def insert_charge(ctx, holding_id, charge, *, source_key=None, charge_id=None):
    charge_id = charge_id or str(uuid.uuid4())
    if ctx.conn.execute('SELECT 1 FROM digital_charges WHERE id=?', (charge_id,)).fetchone():
        raise DomainError('id_taken', '这笔扣费已经记过')
    stamp = now()
    ctx.conn.execute('''INSERT INTO digital_charges(id,holding_id,charged_on,amount,currency,source,source_key,created_at)
        VALUES(?,?,?,?,?,?,?,?)''', (charge_id, holding_id, charge['charged_on'], charge['amount'],
        charge['currency'], charge['source'], source_key, stamp))
    return {'id': charge_id, **charge, 'created_at': stamp}


def history(ctx, holding_id, before, after, reason):
    ctx.conn.execute('''INSERT INTO digital_history(holding_id,before_json,after_json,actor,reason,operation_id,created_at)
        VALUES(?,?,?,?,?,?,?)''', (holding_id, json.dumps(before, ensure_ascii=False) if before is not None else None,
        json.dumps(after, ensure_ascii=False), ctx.actor, reason, ctx._operation_id, now()))
