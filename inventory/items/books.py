"""Persist reviewable book candidates, then apply selected facts through attributes.

Provider I/O happens before these commands. A candidate is bound to the item and
attribute versions observed before querying, so an intervening edit needs review.
"""
import copy
import json

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.errors import DomainError
from inventory.items.attributes import SetAttributes
from inventory.items.isbn import normalize_isbn
from inventory.items.attribute_schema import AttributesInvalid, normalize_document, schema_for
from inventory.values import identifier, now

BOOK_CATEGORY = '书籍与资料/书籍'
INACTIVE_LOOKUPS_PER_BOOK = 20


def book_snapshot(conn, item_id):
    item = conn.execute('SELECT * FROM items WHERE id=?', (identifier(item_id),)).fetchone()
    if item is None:
        raise DomainError('not_found', '物品不存在')
    if item['category'] != BOOK_CATEGORY:
        raise DomainError('invalid', '按 ISBN 补全只适用于书籍与资料/书籍')
    attributes = conn.execute('SELECT version FROM item_attributes WHERE item_id=?', (item['id'],)).fetchone()
    return {**dict(item), 'attribute_version': attributes['version'] if attributes else 0}


def get_book_lookup(conn, item_id, lookup_id):
    row = conn.execute('SELECT * FROM book_lookups WHERE id=? AND item_id=?',
                       (identifier(lookup_id), identifier(item_id))).fetchone()
    if row is None:
        raise DomainError('not_found', '书籍查询候选不存在或已清理，请重新查询')
    return {'id': row['id'], 'item_id': row['item_id'], 'isbn': row['isbn'],
            'item_version': row['item_version'], 'attribute_version': row['attribute_version'],
            'created_at': row['created_at'], **json.loads(row['result'])}


def confirmed_fact(fact):
    return bool(fact) and (fact.get('source') == 'user' or fact.get('confidence') == 'confirmed')


def same_book_value(key, current, candidate):
    if key == 'isbn':
        try:
            return normalize_isbn(current['value']) == normalize_isbn(candidate['value'])
        except (ValueError, KeyError):
            pass
    return current.get('value') == candidate.get('value')


def _prune_lookups(conn, item_id, item_version, attribute_version):
    # Current ready candidates may still be open in another client: keep all of them.
    # Successful application always increments attribute_version, even for equal facts.
    # Receipts and attribute history are independent and remain available for retry/undo.
    conn.execute('''DELETE FROM book_lookups WHERE id IN
        (SELECT id FROM book_lookups WHERE item_id=? AND
            (json_extract(result, '$.status') != 'ready' OR item_version != ? OR attribute_version != ?)
         ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?)''',
        (item_id, item_version, attribute_version, INACTIVE_LOOKUPS_PER_BOOK))


class SaveBookLookup(Command):
    uuid_target = True
    kind = 'books.lookup'
    fields = frozenset(('isbn', 'item_version', 'attribute_version', 'result'))

    def _execute(self, ctx):
        snapshot = book_snapshot(ctx.conn, self.target)
        for key in ('item_version', 'attribute_version'):
            actual = snapshot['version' if key == 'item_version' else key]
            operations._expect_version(actual, self.payload.get(key), '物品或属性已修改，请重新查询', strict=True)
        try:
            isbn = normalize_isbn(self.payload.get('isbn'))
        except ValueError as exc:
            raise DomainError('invalid_isbn', str(exc)) from None
        result = copy.deepcopy(self.payload.get('result'))
        if not isinstance(result, dict) or result.get('status') not in ('ready', 'not_found', 'unavailable'):
            raise DomainError('invalid', '查询结果无效')
        candidates = result.get('candidates')
        if (not isinstance(candidates, list) or len(candidates) > 5
                or (result['status'] == 'ready') != bool(candidates)):
            raise DomainError('invalid', '候选列表与查询状态不一致')
        row = ctx.conn.execute('SELECT document FROM item_attributes WHERE item_id=?', (self.target,)).fetchone()
        current = json.loads(row['document'])['parameters'] if row else {}
        result['current_parameters'] = {key: fact for key, fact in current.items()
                                        if key in schema_for(BOOK_CATEGORY)['parameters']}
        for candidate in candidates:
            try:
                document = normalize_document(BOOK_CATEGORY, candidate['document'], snapshot['model'])
                if normalize_isbn(document['parameters']['isbn']['value']) != isbn:
                    raise ValueError
                for key, fact in document['parameters'].items():
                    if ((fact['source'], fact['confidence']) not in {('datasheet', 'unverified'), ('photo', 'read')}
                            and not (key == 'isbn' and (fact['source'], fact['confidence']) == ('note', 'read'))):
                        raise ValueError
                candidate['document'] = document
                candidate['conflicts'] = [key for key, fact in document['parameters'].items()
                                          if confirmed_fact(current.get(key)) and not same_book_value(key, current[key], fact)]
            except (AttributesInvalid, ValueError, KeyError, TypeError):
                raise DomainError('invalid', '书籍候选属性或 ISBN 无效，不能标成已确认') from None
        operations._reason(ctx, None, default='书籍 ISBN 查询：' + isbn)
        if result['status'] == 'ready':
            # Reuse identical candidates only: changed provider facts remain independently
            # reviewable, and another client's still-open lookup must never be overwritten.
            rows = ctx.conn.execute('''SELECT id,result FROM book_lookups WHERE item_id=?
                AND isbn=? AND item_version=? AND attribute_version=? ORDER BY rowid DESC''',
                (self.target, isbn, snapshot['version'], snapshot['attribute_version']))
            for row in rows:
                if json.loads(row['result']) == result:
                    return get_book_lookup(ctx.conn, self.target, row['id'])
        ctx.conn.execute('''INSERT INTO book_lookups
            (id,item_id,isbn,item_version,attribute_version,result,created_at) VALUES(?,?,?,?,?,?,?)''',
            (ctx._operation_id, self.target, isbn, self.payload['item_version'],
             self.payload['attribute_version'], json.dumps(result, ensure_ascii=False), now()))
        _prune_lookups(ctx.conn, self.target, snapshot['version'], snapshot['attribute_version'])
        return get_book_lookup(ctx.conn, self.target, ctx._operation_id)


class ApplyBookCandidate(Command):
    uuid_target = True
    kind = 'books.apply'
    fields = frozenset(('lookup_id', 'candidate_index', 'fields', 'overwrite_fields', 'reason'))

    def _execute(self, ctx):
        lookup = get_book_lookup(ctx.conn, self.target, self.payload.get('lookup_id'))
        snapshot = book_snapshot(ctx.conn, self.target)
        operations._expect_version(snapshot['version'], lookup['item_version'], '物品已修改，请重新查询', strict=True)
        operations._expect_version(snapshot['attribute_version'], lookup['attribute_version'],
                                   '属性已修改，请重新查询', strict=True)
        index = self.payload.get('candidate_index')
        candidates = lookup.get('candidates', [])
        if lookup['status'] != 'ready' or type(index) is not int or not 0 <= index < len(candidates):
            raise DomainError('invalid', '请选择有效的书籍候选')
        facts = candidates[index]['document']['parameters']
        selected = self.payload.get('fields')
        if (not isinstance(selected, list) or not selected or any(not isinstance(key, str) for key in selected)
                or len(set(selected)) != len(selected) or set(selected) - set(facts)):
            raise DomainError('invalid', '请明确选择要写入的候选属性')
        if 'isbn' not in selected:
            raise DomainError('invalid', '请同时核对并选择 ISBN，避免混用不同版次')
        row = ctx.conn.execute('SELECT document FROM item_attributes WHERE item_id=?', (self.target,)).fetchone()
        document = json.loads(row['document']) if row else {'capabilities': [], 'parameters': {}}
        overwrites = self.payload.get('overwrite_fields', [])
        if (not isinstance(overwrites, list) or any(not isinstance(key, str) for key in overwrites)
                or set(overwrites) - set(selected)):
            raise DomainError('invalid', '覆盖字段必须是本次明确选择的属性')
        for key in selected:
            previous = document['parameters'].get(key)
            if confirmed_fact(previous):
                if same_book_value(key, previous, facts[key]):
                    continue  # Preserve the user's exact value, provenance, evidence and confidence.
                if ctx.actor == 'mcp':
                    raise DomainError('forbidden', '代理不能覆盖已确认的属性，请用户在网页核对', details={'field': key})
                if key not in overwrites:
                    raise DomainError('invalid', '候选与已确认属性冲突，请明确选择覆盖', details={'field': key})
            document['parameters'][key] = facts[key]
        # Composition stays in the owning item domain and shares the outer transaction.
        # No client-supplied source/confidence is accepted or upgraded to confirmed.
        result = SetAttributes({'version': lookup['attribute_version'], 'reason': self.payload.get('reason'),
                                'document': document}, target=self.target)._execute(ctx)
        _prune_lookups(ctx.conn, self.target, snapshot['version'], result['version'])
        return result
