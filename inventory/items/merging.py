"""Atomic item side of candidate merge, composed by the batch command."""
import copy
import json
from decimal import InvalidOperation

from inventory.items.attribute_schema import (
    ITEM_TYPE, AttributesInvalid, mask_document, normalize_document, parameter_allowed, schema_for)
from inventory import _operations_impl as operations
from inventory.errors import DomainError
from inventory.items.attributes import _stored, set_attributes, revert_attributes
from inventory.items.service import item_dict, validate_item, _write
from inventory.quantities import quantity_value, add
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
    current_type = document.get(ITEM_TYPE) if isinstance(document.get(ITEM_TYPE), str) else ''
    incoming_type = incoming.get(ITEM_TYPE) if isinstance(incoming.get(ITEM_TYPE), str) else ''
    if current_type and incoming_type and current_type != incoming_type:
        conflicts.append({'field': 'attributes.item_type', 'existing': current_type, 'candidate': incoming_type})
    from inventory.items.duplicates import compare
    comparison = compare(candidate, item, document, photo_directory)
    warnings = []
    if candidate['location_id'] != item['location_id']:
        warnings.append('候选位置与已有物品不同；同一件合并仍保留已有位置，请先确认实物所在处。')
    result_type = _result_type(document, incoming, {})
    warnings.extend(_type_warnings(item['category'], result_type, document, incoming))
    return {'item': item, 'attribute_version': version, 'conflicts': conflicts,
            'comparison': comparison, 'warnings': warnings,
            'suggested_action': comparison['suggested_action'],
            'attribute_notice': '合并会按取舍写入候选属性（包括序列号）；没有物品类型时沿用候选的类型，对不上的字段会提示而不会整单失败。普通确认入库只写入勾选采用的属性。',
            'photos': list(dict.fromkeys(item['photos'] + candidate['photos'])),
            'candidate_quantity': {key: candidate[key] for key in ('quantity', 'precision', 'unit')},
            'candidate_location_id': candidate['location_id'],
            'attributes': safe_current, 'candidate_attributes': safe_incoming}


def _result_type(current, incoming, choices):
    current_type = current.get(ITEM_TYPE) if isinstance(current.get(ITEM_TYPE), str) else ''
    incoming_type = incoming.get(ITEM_TYPE) if isinstance(incoming.get(ITEM_TYPE), str) else ''
    choice = choices.get('attributes.item_type')
    if choice == 'candidate':
        return incoming_type or current_type
    if choice == 'existing':
        return current_type
    return current_type or incoming_type


def _parameter_label(category, key):
    schema = schema_for(category) or {}
    specs = {}
    specs.update(schema.get('parameters') or {})
    specs.update(schema.get('legacy_parameters') or {})
    for spec in (schema.get('types') or {}).values():
        specs.update(spec.get('parameters') or {})
    return (specs.get(key) or {}).get('label') or key


def _type_warnings(category, item_type, current, incoming):
    warnings = []
    current_parameters = current.get('parameters') or {}
    for key in current_parameters:
        if not parameter_allowed(category, item_type, key):
            warnings.append(f'已有参数「{_parameter_label(category, key)}」不属于合并后的类型，将原样保留。')
    for key in (incoming.get('parameters') or {}):
        if key in current_parameters or parameter_allowed(category, item_type, key):
            continue
        warnings.append(f'候选参数「{_parameter_label(category, key)}」不属于合并后的类型，这次不会写入。')
    return warnings


def _merged_document(category, current, incoming, choices):
    result = copy.deepcopy(current)
    result.setdefault('capabilities', [])
    result.setdefault('parameters', {})
    item_type = _result_type(current, incoming, choices)
    if item_type:
        result[ITEM_TYPE] = item_type
    else:
        result.pop(ITEM_TYPE, None)
    capabilities = {fact['value'] for fact in result['capabilities']}
    for fact in incoming.get('capabilities', []):
        if fact['value'] not in capabilities:
            result['capabilities'].append(copy.deepcopy(fact))
            capabilities.add(fact['value'])
    for key, fact in incoming.get('parameters', {}).items():
        if not parameter_allowed(category, item_type, key):
            continue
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
    incoming = candidate.get('attributes') or {}
    current_type = current.get(ITEM_TYPE) if isinstance(current.get(ITEM_TYPE), str) else ''
    incoming_type = incoming.get(ITEM_TYPE) if isinstance(incoming.get(ITEM_TYPE), str) else ''
    valid_choices = set(MERGE_FIELDS) | {'attributes.' + key for key in incoming.get('parameters', {})}
    if current_type and incoming_type and current_type != incoming_type:
        valid_choices.add('attributes.item_type')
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
                quantity = quantity_value(add(before['quantity'], candidate['quantity']))
            except (ValueError, InvalidOperation):
                raise DomainError('invalid_quantity', '合并后的数量超出有效范围') from None
            fields.update(quantity=quantity, precision='estimate' if 'estimate' in (before['precision'], candidate['precision']) else 'exact')
    document = _merged_document(fields['category'], current, candidate.get('attributes') or {}, choices)
    # Validate against the final category/model, using the existing schema as the
    # sole authority. Unchanged facts outside the resulting type stay; new ones do not.
    comparable = {'capabilities': document.get('capabilities') or [], 'parameters': document.get('parameters') or {}}
    if document.get(ITEM_TYPE):
        comparable[ITEM_TYPE] = document[ITEM_TYPE]
    if comparable != {'capabilities': [], 'parameters': {}}:
        try:
            document = normalize_document(fields['category'], document, fields['model'], stored=current)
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
