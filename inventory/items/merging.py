"""Atomic item side of candidate merge, composed by the batch command."""
import copy
import json
from decimal import Decimal, localcontext

from inventory.items.attribute_schema import mask_document, normalize_document, AttributesInvalid
from inventory import _operations_impl as operations
from inventory.errors import DomainError
from inventory.items.attributes import _stored, set_attributes, revert_attributes
from inventory.items.service import item_dict, validate_item, _write
from inventory.quantities import quantity_value, exact_result
from inventory.items.reversals import record as record_restoration, require_restored

MERGE_FIELDS = ('name', 'model', 'category', 'notes')


def load(conn, item_id):
    row = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
    if row is None:
        raise DomainError('not_found', '目标物品不存在')
    return row


def plan(conn, candidate, item_id, photo_directory=None):
    item = item_dict(load(conn, item_id))
    document, version = _stored(conn, item_id)
    incoming = candidate.get('attributes') or {'capabilities': [], 'parameters': {}}
    conflicts = []
    for key in MERGE_FIELDS:
        if item.get(key) and candidate.get(key) and item[key] != candidate[key]:
            conflicts.append({'field': key, 'existing': item[key], 'candidate': candidate[key]})
    safe_current, safe_incoming = mask_document(document), mask_document(incoming)
    for key, fact in incoming.get('parameters', {}).items():
        current = document.get('parameters', {}).get(key)
        if current and current['value'] != fact['value']:
            conflicts.append({'field': 'attributes.' + key,
                              'existing': safe_current['parameters'][key]['value'],
                              'candidate': safe_incoming['parameters'][key]['value']})
    from inventory.items.duplicates import compare
    comparison = compare(candidate, item, document, photo_directory)
    warnings = []
    if candidate['location_id'] != item['location_id']:
        warnings.append('候选位置与已有物品不同；同一件合并仍保留已有位置，请先确认实物所在处。')
    return {'item': item, 'attribute_version': version, 'conflicts': conflicts,
            'comparison': comparison, 'warnings': warnings,
            'suggested_action': comparison['suggested_action'],
            'attribute_notice': '合并会将识别出的属性（包括序列号）按取舍写入已有物品；普通确认入库只保留在候选中。',
            'photos': list(dict.fromkeys(item['photos'] + candidate['photos'])),
            'candidate_quantity': {key: candidate[key] for key in ('quantity', 'precision', 'unit')},
            'candidate_location_id': candidate['location_id'],
            'attributes': safe_current, 'candidate_attributes': safe_incoming}


def _merged_document(current, incoming, choices):
    result = copy.deepcopy(current)
    capabilities = {fact['value'] for fact in result['capabilities']}
    for fact in incoming.get('capabilities', []):
        if fact['value'] not in capabilities:
            result['capabilities'].append(copy.deepcopy(fact))
            capabilities.add(fact['value'])
    for key, fact in incoming.get('parameters', {}).items():
        if key not in result['parameters'] or choices.get('attributes.' + key) == 'candidate':
            result['parameters'][key] = copy.deepcopy(fact)
    return result


def merge(ctx, candidate, payload, *, reason):
    row = load(ctx.conn, payload.get('item_id'))
    operations._expect_version(row['version'], payload.get('item_version'), '目标物品已更新，请重新核对', strict=True)
    current, attribute_version = _stored(ctx.conn, row['id'])
    operations._expect_version(attribute_version, payload.get('attribute_version'), '目标属性已更新，请重新核对', strict=True)
    before = item_dict(row)
    if row['condition'] in ('disposed', 'incoming'):
        raise DomainError('not_on_hand', '目标物品已处理或待到货，请先核对库存状态')
    choices = payload.get('choices', {})
    valid_choices = set(MERGE_FIELDS) | {'attributes.' + key for key in (candidate.get('attributes') or {}).get('parameters', {})}
    if not isinstance(choices, dict) or set(choices) - valid_choices or any(value not in ('existing', 'candidate') for value in choices.values()):
        raise DomainError('invalid', '字段取舍只能选择已有值或候选值')
    fields = dict(before)
    for key in MERGE_FIELDS:
        if candidate.get(key) and (not fields.get(key) or choices.get(key) == 'candidate'):
            fields[key] = candidate[key]
    photos = payload.get('photos')
    if (not isinstance(photos, list) or any(not isinstance(p, str) for p in photos)
            or len(set(photos)) != len(photos) or not set(photos).issubset(before['photos'] + candidate['photos'])):
        raise DomainError('invalid', '请选择已有物品与候选中的照片')
    fields['photos'] = photos
    mode = payload.get('quantity_mode')
    if mode not in ('same_item', 'add_stock'):
        raise DomainError('invalid', '请选择同一件物品或追加散装数量')
    if mode == 'add_stock':
        if candidate['condition'] in ('incoming', 'disposed'):
            raise DomainError('not_on_hand', '待到货或已处理的候选不能追加现存数量，请先核对状态或另建份额')
        if candidate['condition'] != before['condition']:
            raise DomainError('invalid_state', '候选与目标实物状态不同，请先核对状态或另建库存份额')
        if before['unit'] != candidate['unit']:
            raise DomainError('unit_mismatch', '单位不同，请先核对；袋与件不能自动换算')
        if before['location_id'] != candidate['location_id']:
            raise DomainError('same_location', '追加数量需放回已有位置；新位置请新建库存份额')
        if before['precision'] == 'unknown' or candidate['precision'] == 'unknown':
            fields.update(quantity=None, precision='unknown')
        else:
            try:
                left, right = Decimal(str(before['quantity'])), Decimal(str(candidate['quantity']))
                # Align both operands' least significant places, with one extra
                # digit for carry. Decimal must not round before exact_result.
                with localcontext() as arithmetic:
                    arithmetic.prec = max(left.adjusted(), right.adjusted()) - min(
                        left.as_tuple().exponent, right.as_tuple().exponent) + 2
                    quantity = quantity_value(exact_result(left + right))
            except ValueError:
                raise DomainError('invalid_quantity', '合并后的数量超出有效范围') from None
            fields.update(quantity=quantity, precision='estimate' if 'estimate' in (before['precision'], candidate['precision']) else 'exact')
    document = _merged_document(current, candidate.get('attributes') or {}, choices)
    # Validate against the final category/model, using the existing schema as the
    # sole authority. Never silently discard facts when changing category.
    if document != {'capabilities': [], 'parameters': {}}:
        try:
            normalize_document(fields['category'], document, fields['model'])
        except AttributesInvalid as exc:
            raise DomainError('invalid', str(exc)) from None
    after = _write(ctx, row['id'], validate_item(ctx, fields), before=row, reason=reason)
    history_id = ctx.conn.execute('SELECT MAX(id) FROM history WHERE item_id=?', (row['id'],)).fetchone()[0]
    # Field-only revert must not reverse half a composite merge or cross it.
    ctx.conn.execute('INSERT INTO stock_item_events(item_id,version,history_id,operation_id,actor,kind) VALUES(?,?,?,?,?,?)',
                     (row['id'], after['version'], history_id, ctx._operation_id, ctx.actor, 'candidate_merge'))
    attribute_history_id = None
    if document != current:
        result = set_attributes(ctx, row['id'], {'document': document, 'version': attribute_version}, reason=reason)
        attribute_version, attribute_history_id = result['version'], result['history_id']
    return {'item': after, 'history_id': history_id, 'attribute_history_id': attribute_history_id,
            'attribute_version': attribute_version}


def revert(ctx, record, *, reason):
    row = load(ctx.conn, record['item_id'])
    # Follow explicit undo ancestry, never equal values or user-written reasons.
    require_restored(ctx.conn, row['id'], 'item', row['version'], record['item_version'])
    _, version = _stored(ctx.conn, row['id'])
    require_restored(ctx.conn, row['id'], 'attributes', version, record['attribute_version'])
    history = ctx.conn.execute('SELECT * FROM history WHERE id=? AND item_id=?',
                               (record['history_id'], row['id'])).fetchone()
    restored = json.loads(history['before_json'])
    after = _write(ctx, row['id'], validate_item(ctx, restored), before=row, reason=reason)
    history_id = ctx.conn.execute('SELECT MAX(id) FROM history WHERE item_id=?', (row['id'],)).fetchone()[0]
    ctx.conn.execute('INSERT INTO stock_item_events(item_id,version,history_id,operation_id,actor,kind) VALUES(?,?,?,?,?,?)',
                     (row['id'], after['version'], history_id, ctx._operation_id, ctx.actor, 'candidate_merge_revert'))
    record_restoration(ctx, row['id'], 'item', after['version'], restored['version'])
    undo_attribute_history_id = None
    if record['attribute_history_id'] is not None:
        result = revert_attributes(ctx, row['id'], {'version': version, 'history_id': record['attribute_history_id']}, reason=reason)
        undo_attribute_history_id = result['history_id']
    return {'item': after, 'undo_attribute_history_id': undo_attribute_history_id}
