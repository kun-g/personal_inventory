"""Pure category attribute schemas, validation, extraction and presentation rules."""
import copy
import json
import re
from datetime import date
from pathlib import Path

from categories import GROUPS, LEAVES
from inventory.items.prompt import extraction_prompt
from inventory.quantities import quantity_value

_RAW = json.loads((Path(__file__).resolve().parents[2] / 'attribute_schemas.json').read_text(encoding='utf-8'))
_KEY = re.compile(r'[a-z][a-z0-9_]{0,31}\Z')
PAIRS = {
    'photo': frozenset({'read', 'inferred'}),
    'note': frozenset({'read'}),
    'narration': frozenset({'read'}),
    'datasheet': frozenset({'unverified', 'confirmed'}),
    'user': frozenset({'confirmed'}),
    'record': frozenset({'inferred', 'confirmed'}),
}
EXTRACTION_SOURCES = frozenset({'photo', 'note', 'narration'})
_NARRATION = ('讲解：', '讲解:', '讲解转写：', '讲解转写:', '[讲解]')
_THRESHOLD = re.compile(
    r'^(?P<op>少于|低于|不足|不超过|不多于|<=|≤|<)\s*(?P<quantity>\d+(?:\.\d+)?)\s*(?P<unit>\S+)\Z')
_THRESHOLD_OPS = {
    '少于': '<', '低于': '<', '不足': '<', '<': '<',
    '<=': '<=', '≤': '<=', '不超过': '<=', '不多于': '<=',
}
_EXPIRY = re.compile(r'\d{4}-\d{2}-\d{2}\Z')
CONSUMABLE_CATEGORY = '电子工具与耗材/耗材'
CONSUMABLE_KEYS = {
    'remaining_quantity': '耗材余量',
    'remaining_precision': '余量精度',
    'remaining_unit': '余量单位',
    'restock_threshold': '补货阈值',
    'expires_on': '有效期',
    'moisture_proof': '是否防潮',
    'desiccant_replaced_on': '上次更换干燥剂',
}
EMPTY = {'capabilities': [], 'parameters': {}}
ITEM_TYPE = 'item_type'
_MAX_CAPABILITIES = 12
_MAX_PARAMETERS = 24
_CUSTOM_KEY_LIMIT = 32
_SERIAL_ALIASES = frozenset({'sn', 's/n', 'serial', '序列号'})


class AttributesInvalid(ValueError):
    pass


def _completion(raw):
    """Reject malformed local configuration at schema load, before serving reads."""
    from inventory.items.completion import ANGLES, FIELD_LABELS

    def fields(value):
        if (not isinstance(value, list) or
                any(not isinstance(f, str) or f not in FIELD_LABELS for f in value) or
                len(value) != len(set(value))):
            raise AttributesInvalid('补全模式的 fields 必须是不重复的物品文本字段')
        return list(value)

    if not isinstance(raw, dict) or set(raw) - {'fields', 'photos'}:
        raise AttributesInvalid('补全模式必须是 fields/photos 对象')
    result = {'fields': fields(raw.get('fields', []))}
    if 'photos' not in raw:
        return result
    if not isinstance(raw['photos'], list):
        raise AttributesInvalid('补全模式的 photos 必须是数组')
    photos, seen = [], set()
    for photo in raw['photos']:
        if not isinstance(photo, dict) or set(photo) - {'angle', 'label', 'tip', 'fields'}:
            raise AttributesInvalid('补全模式的照片项无效')
        angle = photo.get('angle')
        if not isinstance(angle, str) or angle not in ANGLES or angle in seen:
            raise AttributesInvalid('补全模式的照片 angle 无效或重复')
        for key, limit in [('label', 80), ('tip', 300)]:
            value = photo.get(key)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise AttributesInvalid(f'补全模式的照片 {key} 缺失或无效')
        photos.append({'angle': angle, 'label': photo['label'].strip(), 'tip': photo['tip'].strip(),
                       'fields': fields(photo.get('fields', []))})
        seen.add(angle)
    result['photos'] = photos
    return result


def _keywords(path):
    parent, _, leaf = path.partition('/')
    group = GROUPS.get(parent)
    if group is None:
        return []
    for child in group['children']:
        if child['name'] == leaf:
            return list(child['keywords'])
    return []


def _parameter_spec(key, spec):
    if not _KEY.fullmatch(key) or not isinstance(spec, dict) or not spec.get('label'):
        raise AttributesInvalid(f'属性模式的参数键无效：{key}')
    choices = spec.get('choices') or []
    if (not isinstance(choices, list) or any(not isinstance(item, str) or not item.strip() for item in choices)
            or len(choices) != len(set(choices))):
        raise AttributesInvalid(f'属性模式的可选值无效：{key}')
    expanded = {
        'label': spec['label'],
        'required': bool(spec.get('required', False)),
        'identity': bool(spec.get('identity', False)),
        'mask': bool(spec.get('mask', False)),
        'capture': spec.get('capture', ''),
    }
    if choices:
        expanded['choices'] = [item.strip() for item in choices]
    return expanded


def _parameters(raw):
    if not isinstance(raw, dict):
        raise AttributesInvalid('属性模式的参数必须是对象')
    return {key: _parameter_spec(key, spec) for key, spec in raw.items()}


def _legacy_parameters(raw):
    if not raw:
        return {}
    if not isinstance(raw, list) or len(raw) != len(set(raw)):
        raise AttributesInvalid('旧参数键无效或重复')
    source = _RAW['templates']['computer']['parameters']
    legacy = {}
    for key in raw:
        if key not in source:
            raise AttributesInvalid(f'旧参数不在既有模板中：{key}')
        legacy[key] = _parameter_spec(key, source[key])
    return legacy


def _types(raw, path):
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise AttributesInvalid('物品类型必须是对象')
    keywords = set(_keywords(path)) if path else set()
    types = {}
    for name, spec in raw.items():
        if path and name not in keywords:
            raise AttributesInvalid(f'物品类型须使用分类表里已有的关键词：{name}')
        if not isinstance(spec, dict) or set(spec) - {'inherit', 'parameters'}:
            raise AttributesInvalid(f'物品类型的配置无效：{name}')
        inherit = bool(spec.get('inherit', False))
        if inherit and spec.get('parameters'):
            raise AttributesInvalid(f'继承分类字段的类型不再单列参数：{name}')
        parameters = {} if inherit else _parameters(spec.get('parameters') or {})
        types[name] = {'inherit': inherit, 'parameters': parameters, 'custom': not inherit and not parameters}
    return types


def _expand(entry, path=''):
    if 'template' in entry:
        base = copy.deepcopy(_RAW['templates'][entry['template']])
        overlay = {key: value for key, value in entry.items() if key != 'template'}
        parameters = {key: dict(spec) for key, spec in base.get('parameters', {}).items()}
        for key, spec in overlay.get('parameters', {}).items():
            parameters[key] = {**parameters.get(key, {}), **spec}
        capabilities = overlay.get('capabilities', base.get('capabilities', []))
        entry = {**base, **overlay, 'parameters': parameters, 'capabilities': capabilities}
    parameters = _parameters(entry.get('parameters', {}))
    capabilities = list(entry.get('capabilities', []))
    if any(not isinstance(name, str) or not name.strip() for name in capabilities) or len(capabilities) != len(set(capabilities)):
        raise AttributesInvalid('属性模式的能力词无效或重复')
    expanded = {'capabilities': capabilities, 'parameters': parameters}
    types = _types(entry.get('types'), path)
    legacy = _legacy_parameters(entry.get('legacy_parameters'))
    if types:
        expanded['types'] = types
    if legacy:
        expanded['legacy_parameters'] = legacy
    if 'completion' in entry:
        expanded['completion'] = _completion(entry['completion'])
    if entry.get('shared_with'):
        expanded['shared_with'] = entry['shared_with']
    return expanded


SCHEMAS = {path: _expand(entry, path) for path, entry in _RAW['schemas'].items()}
if set(SCHEMAS) - LEAVES:
    raise AttributesInvalid('属性模式引用了分类表中没有的分类：' + '、'.join(sorted(set(SCHEMAS) - LEAVES)))


def schema_for(category):
    schema = SCHEMAS.get(category)
    return copy.deepcopy(schema) if schema else None



def extraction_instructions(category):
    return extraction_prompt(category)


def public_schemas():
    schemas = {}
    for path, schema in SCHEMAS.items():
        schemas[path] = {**copy.deepcopy(schema), 'extraction': extraction_prompt(path)}
    return {
        'confidence_by_source': {source: sorted(values) for source, values in PAIRS.items()},
        'schemas': schemas,
    }


def empty_document():
    return {'capabilities': [], 'parameters': {}}


def threshold_parts(value):
    """Parse a restock threshold such as ``少于 1 卷``. Shared with issue #35."""
    if not isinstance(value, str):
        return None
    match = _THRESHOLD.fullmatch(value.strip())
    if not match:
        return None
    try:
        quantity = quantity_value(match['quantity'])
    except ValueError:
        return None
    number = int(quantity) if quantity.is_integer() else quantity
    return {'raw': value.strip(), 'operator': _THRESHOLD_OPS[match['op']], 'quantity': number, 'unit': match['unit']}


def _real_date(value):
    if not isinstance(value, str) or not _EXPIRY.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def consumable_value_ok(key, value):
    if key == 'restock_threshold':
        return threshold_parts(value) is not None
    if key in ('expires_on', 'desiccant_replaced_on'):
        return _real_date(value)
    if key == 'moisture_proof':
        return value in ('是', '否')
    if key == 'remaining_quantity':
        try:
            quantity_value(value)
            return True
        except ValueError:
            return False
    if key == 'remaining_precision':
        return value in ('exact', 'estimate', 'unknown')
    if key == 'remaining_unit':
        return isinstance(value, str) and 1 <= len(value.strip()) <= 20
    return True


def consumable_traits(document):
    """Threshold, expiry and moisture as #35 computes them, read from attributes."""
    parameters = (document or empty_document()).get('parameters') or {}

    def raw(key):
        fact = parameters.get(key) or {}
        return fact.get('value') if isinstance(fact, dict) else None

    expires = raw('expires_on')
    moisture = raw('moisture_proof')
    replaced = raw('desiccant_replaced_on')
    precision = raw('remaining_precision')
    unit = raw('remaining_unit') or ''
    quantity = None
    if precision in ('exact', 'estimate') and unit:
        try:
            quantity = quantity_value(raw('remaining_quantity'))
        except ValueError:
            pass
    return {
        'threshold': threshold_parts(raw('restock_threshold') or ''),
        'expires_on': expires if _real_date(expires or '') else None,
        'damp_sensitive': {'是': True, '否': False}.get(moisture),
        'quantity': quantity,
        'precision': precision if quantity is not None else 'unknown',
        'unit': unit,
        'desiccant_replaced_on': replaced if _real_date(replaced or '') else None,
    }


def _fact(raw):
    if not isinstance(raw, dict) or set(raw) - {'value', 'source', 'confidence', 'evidence'}:
        raise AttributesInvalid('每项属性只能包含 value、source、confidence、evidence')
    value = raw.get('value')
    source = raw.get('source')
    confidence = raw.get('confidence')
    evidence = raw.get('evidence', '')
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
        raise AttributesInvalid('属性值需为 1–120 字')
    if not isinstance(source, str) or not isinstance(confidence, str) or source not in PAIRS or confidence not in PAIRS[source]:
        raise AttributesInvalid('来源和置信度不匹配')
    if not isinstance(evidence, str) or len(evidence.strip()) > 300:
        raise AttributesInvalid('证据需为不超过 300 字的文本')
    if source == 'datasheet' and not evidence.strip():
        raise AttributesInvalid('资料来源必须写下证据')
    return {'value': value.strip(), 'source': source, 'confidence': confidence, 'evidence': evidence.strip()}


def _loose_fact(raw):
    """Model output is untrusted. Drop anything that is not a clear photo, note or narration."""
    if not isinstance(raw, dict):
        return None
    source = raw.get('source')
    if not isinstance(source, str) or source not in EXTRACTION_SOURCES or raw.get('confidence') != 'read':
        return None
    value, evidence = raw.get('value'), raw.get('evidence', '')
    if not isinstance(value, str) or not isinstance(evidence, str):
        return None
    value, evidence = value.strip(), evidence.strip()
    if not value or len(value) > 120 or not evidence or len(evidence) > 300:
        return None
    return {'value': value, 'source': source, 'confidence': 'read', 'evidence': evidence}


def source_texts(note='', photo_notes=None, photos=None):
    """Split batch text into 说明 and 讲解. A leading 讲解 marker marks a transcript."""
    notes, narrations = [], []
    if isinstance(note, str) and note.strip():
        notes.append(note)
    if not isinstance(photo_notes, dict):
        return notes, narrations
    keys = list(photos) if photos is not None else list(photo_notes)
    for key in keys:
        text = photo_notes.get(key, '')
        if not isinstance(text, str) or not text.strip():
            continue
        stripped = text.lstrip()
        if stripped.startswith(_NARRATION):
            narrations.append(stripped)
        else:
            notes.append(text)
    return notes, narrations


def _grounded(fact, notes, narrations, *, parameter):
    evidence = fact['evidence']
    if fact['source'] == 'photo':
        return fact['value'] in evidence if parameter else True
    pool = notes if fact['source'] == 'note' else narrations
    if not any(evidence in text for text in pool):
        return False
    return fact['value'] in evidence if parameter else True


def _choice_ok(spec, value):
    choices = (spec or {}).get('choices') or []
    return not choices or value in choices


def _custom_key(key):
    if not isinstance(key, str) or key != key.strip() or not key or len(key) > _CUSTOM_KEY_LIMIT:
        return False
    return not any(character.isspace() for character in key) and '•' not in key


def _schema_parameter_keys(schema):
    keys = set((schema or {}).get('parameters') or {})
    keys.update(((schema or {}).get('legacy_parameters') or {}))
    for spec in ((schema or {}).get('types') or {}).values():
        keys.update((spec.get('parameters') or {}))
    return keys


def _reject_custom_key(schema, key):
    if key.casefold() in _SERIAL_ALIASES:
        raise AttributesInvalid('序列号请使用 serial_number，不能写成自定义参数')
    if key in _schema_parameter_keys(schema):
        raise AttributesInvalid('自定义参数不能与该分类已有字段重名')


def _stored_type(document):
    if not isinstance(document, dict):
        return ''
    value = document.get(ITEM_TYPE) or ''
    return value if isinstance(value, str) else ''


def extraction_parameters(schema):
    """Category fields plus every type's own fields. Legacy computer fields stay out of new extractions."""
    parameters = dict(schema.get('parameters') or {})
    for spec in (schema.get('types') or {}).values():
        if spec.get('inherit'):
            continue
        for key, field in (spec.get('parameters') or {}).items():
            parameters.setdefault(key, field)
    return parameters


def _effective_parameters(schema, item_type):
    shared = dict(schema.get('parameters') or {})
    if not item_type:
        return shared
    spec = (schema.get('types') or {}).get(item_type)
    if spec is None or spec.get('inherit'):
        return shared
    return {**shared, **spec.get('parameters', {})}


def parameter_allowed(category, item_type, key):
    """Whether a new parameter may be stored for this category and type."""
    schema = schema_for(category)
    if schema is None:
        return True
    if item_type not in (schema.get('types') or {}):
        item_type = ''
    if key in _writable_specs(schema, item_type):
        return True
    if allows_custom(category, item_type):
        return key not in _schema_parameter_keys(schema) and key.casefold() not in _SERIAL_ALIASES
    return False


def parameter_specs(category, document=None):
    """Fields that apply to this document. Unknown or empty types use the category fields."""
    schema = schema_for(category)
    if schema is None:
        return None
    item_type = _stored_type(document)
    if item_type not in (schema.get('types') or {}):
        item_type = ''
    return _effective_parameters(schema, item_type)


def _writable_specs(schema, item_type):
    specs = _effective_parameters(schema, item_type)
    if not item_type:
        specs = {**specs, **(schema.get('legacy_parameters') or {})}
    return specs


def allows_custom(category, item_type=''):
    schema = schema_for(category)
    if schema is None:
        return True
    spec = (schema.get('types') or {}).get(item_type or '')
    return bool(spec and spec.get('custom'))


def _clean_item_type(value, schema):
    if value is None or value == '':
        return ''
    if not isinstance(value, str) or value != value.strip() or len(value) > _CUSTOM_KEY_LIMIT:
        raise AttributesInvalid('物品类型无效')
    if schema is None:
        return value
    if value not in (schema.get('types') or {}):
        raise AttributesInvalid('该分类没有这个物品类型')
    return value


def suggest_item_type(category, *, name='', model='', document=None):
    """Pick one type when the name or distinctive fields identify it. Ambiguous cases stay empty."""
    schema = schema_for(category)
    types = (schema or {}).get('types') or {}
    if not types:
        return ''
    current = _stored_type(document)
    if current in types:
        return current
    words = f'{name or ""} {model or ""}'.casefold()
    hits = [label for label in sorted(types, key=len, reverse=True) if label.casefold() in words]
    chosen = []
    for label in hits:
        folded = label.casefold()
        if any(folded in earlier.casefold() and folded != earlier.casefold() for earlier in chosen):
            continue
        chosen.append(label)
    if len(chosen) == 1:
        return chosen[0]
    owners = {}
    for label, spec in types.items():
        for key in spec.get('parameters') or {}:
            owners.setdefault(key, set()).add(label)
    pointed = set()
    for key in (document or {}).get('parameters') or {}:
        labels = owners.get(key)
        if labels and len(labels) == 1:
            pointed |= labels
    if len(pointed) == 1:
        return next(iter(pointed))
    return ''


def accept_extraction(category, raw, *, note='', photo_notes=None, photos=None):
    """Keep only schema fields the model could point at. Unclear or invented values are omitted."""
    schema = schema_for(category)
    if schema is None or not isinstance(raw, dict):
        return empty_document()
    notes, narrations = source_texts(note, photo_notes, photos)
    capabilities, seen = [], set()
    raw_capabilities = raw.get('capabilities')
    if isinstance(raw_capabilities, list):
        for item in raw_capabilities:
            fact = _loose_fact(item)
            if fact is None or fact['value'] not in schema['capabilities'] or fact['value'] in seen:
                continue
            if not _grounded(fact, notes, narrations, parameter=False):
                continue
            seen.add(fact['value'])
            capabilities.append(fact)
    allowed = extraction_parameters(schema)
    parameters = {}
    raw_parameters = raw.get('parameters')
    if isinstance(raw_parameters, dict):
        for key, item in raw_parameters.items():
            spec = allowed.get(key)
            if spec is None:
                continue
            fact = _loose_fact(item)
            if fact is None or not consumable_value_ok(key, fact['value']) or not _choice_ok(spec, fact['value']):
                continue
            if not _grounded(fact, notes, narrations, parameter=True):
                continue
            parameters[key] = fact
    document = {'capabilities': capabilities, 'parameters': parameters}
    item_type = raw.get(ITEM_TYPE)
    if isinstance(item_type, str) and item_type in schema.get('types', {}):
        document[ITEM_TYPE] = item_type
    return document


def _normalize_capabilities(schema, capabilities):
    if not isinstance(capabilities, list) or len(capabilities) > _MAX_CAPABILITIES:
        raise AttributesInvalid('能力最多 12 项')
    allowed = set((schema or {}).get('capabilities') or [])
    seen = set()
    normalized = []
    for raw in capabilities:
        fact = _fact(raw)
        if schema is None or fact['value'] not in allowed:
            raise AttributesInvalid('该分类还没有属性模式' if schema is None else '只能使用该分类列出的能力')
        if fact['value'] in seen:
            raise AttributesInvalid('能力不能重复')
        seen.add(fact['value'])
        normalized.append(fact)
    return normalized


def _same_stored_fact(fact, previous):
    if not isinstance(previous, dict):
        return False
    return fact == {
        'value': previous.get('value'),
        'source': previous.get('source'),
        'confidence': previous.get('confidence'),
        'evidence': previous.get('evidence') or '',
    }


def _preserved_schema_keys(schema, specs, parameters, stored):
    """A custom type keeps stored schema fields; a new key with the same name is still refused."""
    reserved = _schema_parameter_keys(schema) - set(specs)
    stored_parameters = (stored or {}).get('parameters') or {}
    rest, preserved = {}, {}
    for key, raw in parameters.items():
        if key not in reserved:
            rest[key] = raw
            continue
        fact = _fact(raw)
        if not _same_stored_fact(fact, stored_parameters.get(key)):
            raise AttributesInvalid('自定义参数不能与该分类已有字段重名')
        preserved[key] = fact
    return rest, preserved


def _preserved_parameters(specs, parameters, stored):
    """Keep facts the current type does not list when they are written back unchanged."""
    stored_parameters = (stored or {}).get('parameters') or {}
    rest, preserved = {}, {}
    for key, raw in parameters.items():
        if key in specs:
            rest[key] = raw
            continue
        fact = _fact(raw)
        if not _same_stored_fact(fact, stored_parameters.get(key)):
            raise AttributesInvalid('该分类没有这个参数')
        preserved[key] = fact
    return rest, preserved


def _normalize_parameters(specs, parameters, *, custom, schema=None):
    if not isinstance(parameters, dict) or len(parameters) > _MAX_PARAMETERS:
        raise AttributesInvalid('参数最多 24 项')
    normalized = {}
    for key, raw in parameters.items():
        spec = specs.get(key) if specs is not None else None
        if spec is None and not custom:
            raise AttributesInvalid('该分类没有这个参数')
        if spec is None:
            _reject_custom_key(schema, key)
            if not _custom_key(key):
                raise AttributesInvalid('自定义参数名需为 1–32 字且不含空白')
        fact = _fact(raw)
        if spec is not None and (not consumable_value_ok(key, fact['value']) or not _choice_ok(spec, fact['value'])):
            raise AttributesInvalid(f'{spec["label"]}的写法无效')
        normalized[key] = fact
    return normalized


def normalize_document(category, document, model, *, stored=None):
    schema = schema_for(category)
    if not isinstance(document, dict) or set(document) - {'capabilities', 'parameters', ITEM_TYPE}:
        raise AttributesInvalid('属性只接受 capabilities、parameters 和 item_type')
    if 'capabilities' not in document or 'parameters' not in document:
        raise AttributesInvalid('需要同时给出 capabilities 和 parameters；未给出的部分不会保留')
    item_type = _clean_item_type(document.get(ITEM_TYPE, ''), schema)
    capabilities = document['capabilities']
    if not isinstance(capabilities, list):
        raise AttributesInvalid('能力最多 12 项')
    if schema is None and capabilities:
        raise AttributesInvalid('该分类还没有属性模式')
    normalized_capabilities = _normalize_capabilities(schema, capabilities) if schema is not None else []
    specs = None if schema is None else _writable_specs(schema, item_type)
    raw_parameters = document['parameters']
    preserved = {}
    if schema is not None and item_type and isinstance(raw_parameters, dict):
        if allows_custom(category, item_type):
            raw_parameters, preserved = _preserved_schema_keys(schema, specs, raw_parameters, stored)
        else:
            raw_parameters, preserved = _preserved_parameters(specs, raw_parameters, stored)
    normalized_parameters = _normalize_parameters(
        specs, raw_parameters, custom=allows_custom(category, item_type), schema=schema)
    normalized_parameters.update(preserved)
    facts = normalized_capabilities + list(normalized_parameters.values())
    # Books use their validated ISBN as the edition identifier, without duplicating it in model.
    book_isbn = False
    if category == '书籍与资料/书籍' and 'isbn' in normalized_parameters:
        from inventory.items.isbn import normalize_isbn
        try:
            normalize_isbn(normalized_parameters['isbn']['value'])
            book_isbn = True
        except ValueError:
            pass
    if any(fact['source'] == 'datasheet' for fact in facts) and not (str(model or '').strip() or book_isbn):
        raise AttributesInvalid('型号未确认，不能按资料补属性')
    normalized = {'capabilities': normalized_capabilities, 'parameters': normalized_parameters}
    if item_type:
        normalized[ITEM_TYPE] = item_type
    return normalized


def adopted_document(category, extracted, selection, model=''):
    """Turn an explicit review selection into a document. None means nothing was adopted."""
    if not isinstance(selection, dict) or set(selection) - {ITEM_TYPE, 'parameters', 'capabilities', 'adopted_by'}:
        raise AttributesInvalid('属性采用的格式无效')
    extracted = extracted if isinstance(extracted, dict) else empty_document()
    if ITEM_TYPE in selection:
        item_type = selection.get(ITEM_TYPE) or ''
    else:
        item_type = _stored_type(extracted)
    if not isinstance(item_type, str):
        raise AttributesInvalid('物品类型无效')
    raw_parameters = selection.get('parameters', {})
    raw_capabilities = selection.get('capabilities', [])
    if not isinstance(raw_parameters, dict) or not isinstance(raw_capabilities, list):
        raise AttributesInvalid('属性采用的格式无效')
    extracted_parameters = extracted.get('parameters') or {}
    extracted_capabilities = {
        fact.get('value'): fact for fact in extracted.get('capabilities') or [] if isinstance(fact, dict)}
    parameters = {}
    for key, value in raw_parameters.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise AttributesInvalid('属性采用的格式无效')
        value = value.strip()
        if not value:
            continue
        previous = extracted_parameters.get(key)
        if isinstance(previous, dict) and previous.get('value') == value:
            parameters[key] = {
                'value': previous['value'], 'source': previous.get('source'),
                'confidence': previous.get('confidence'), 'evidence': previous.get('evidence', '')}
        else:
            parameters[key] = {'value': value, 'source': 'user', 'confidence': 'confirmed', 'evidence': ''}
    capabilities = []
    for name in raw_capabilities:
        if not isinstance(name, str) or not name.strip():
            raise AttributesInvalid('属性采用的格式无效')
        previous = extracted_capabilities.get(name)
        if isinstance(previous, dict) and previous.get('value') == name:
            capabilities.append({
                'value': previous['value'], 'source': previous.get('source'),
                'confidence': previous.get('confidence'), 'evidence': previous.get('evidence', '')})
        else:
            capabilities.append({'value': name.strip(), 'source': 'user', 'confidence': 'confirmed', 'evidence': ''})
    item_type = item_type.strip()
    if not item_type and not parameters and not capabilities:
        return None
    document = {'capabilities': capabilities, 'parameters': parameters}
    if item_type:
        document[ITEM_TYPE] = item_type
    return normalize_document(category, document, model)


def gap_report(category, document):
    document = document or empty_document()
    schema = schema_for(category)
    if schema is None:
        return {
            'has_schema': False,
            'missing': [],
            'optional_missing': [],
            'unknown_keys': [],
            'unknown_capabilities': sorted(fact.get('value', '') for fact in document.get('capabilities', [])),
        }
    specs = parameter_specs(category, document) or {}
    retained = set(specs)
    if not _stored_type(document) or _stored_type(document) not in (schema.get('types') or {}):
        retained |= set(schema.get('legacy_parameters') or {})
    unknown_keys = sorted(key for key in document.get('parameters', {}) if key not in retained)
    allowed = set(schema['capabilities'])
    unknown_capabilities = sorted(
        fact.get('value', '') for fact in document.get('capabilities', []) if fact.get('value') not in allowed)
    missing = []
    optional_missing = []
    for key, spec in specs.items():
        fact = document.get('parameters', {}).get(key)
        if fact and str(fact.get('value', '')).strip():
            continue
        slot = {'key': key, 'label': spec['label'], 'capture': spec['capture'], 'identity': spec['identity'], 'mask': spec['mask']}
        (missing if spec['required'] else optional_missing).append(slot)
    return {
        'has_schema': True,
        'missing': missing,
        'optional_missing': optional_missing,
        'unknown_keys': unknown_keys,
        'unknown_capabilities': unknown_capabilities,
    }


def matches(document, *, capability='', parameter='', value='', item_type=''):
    document = document or empty_document()
    if item_type and document.get(ITEM_TYPE) != item_type:
        return False
    if capability and not any(fact.get('value') == capability for fact in document.get('capabilities', [])):
        return False
    if parameter and document.get('parameters', {}).get(parameter, {}).get('value') != value:
        return False
    return True


def masked_serial(value):
    """Last four characters stay visible. Shorter values are unchanged."""
    text = '' if value is None else str(value)
    if len(text) <= 4:
        return text
    return '•' * (len(text) - 4) + text[-4:]


def mask_flags():
    """Parameter keys whose schema sets mask, across every category and type."""
    flags = {}

    def absorb(parameters):
        for key, spec in (parameters or {}).items():
            flags[key] = flags.get(key, False) or bool(spec.get('mask'))

    for schema in SCHEMAS.values():
        absorb(schema['parameters'])
        absorb(schema.get('legacy_parameters'))
        for spec in (schema.get('types') or {}).values():
            absorb(spec.get('parameters'))
    return flags


def mask_selection(selection):
    """Hide masked parameter values inside an adoption record. Other keys stay put."""
    if not isinstance(selection, dict) or not isinstance(selection.get('parameters'), dict):
        return selection
    flags = mask_flags()
    masked = dict(selection)
    masked['parameters'] = {
        key: masked_serial(value) if flags.get(key) and isinstance(value, str) else value
        for key, value in selection['parameters'].items()
    }
    return masked


def mask_agent_batch(batch):
    """Copy a batch view and hide serials in extracted documents and adopted selections."""
    masked = copy.deepcopy(batch)

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get('attribute_selection'), dict):
                node['attribute_selection'] = mask_selection(node['attribute_selection'])
            document = node.get('attributes')
            if isinstance(document, dict) and ('parameters' in document or 'capabilities' in document):
                node['attributes'] = mask_document(document)
            for key, value in node.items():
                if key not in ('attributes', 'attribute_selection'):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(masked)
    return masked


def mask_document(document):
    """Copy a document and hide masked parameters' values and evidence."""
    masked = copy.deepcopy(document or empty_document())
    flags = mask_flags()
    for key, fact in (masked.get('parameters') or {}).items():
        if not flags.get(key) or not isinstance(fact, dict):
            continue
        if 'value' in fact:
            fact['value'] = masked_serial(fact['value'])
        if fact.get('evidence'):
            fact['evidence'] = masked_serial(fact['evidence'])
    return masked


def keep_masked_originals(document, current):
    """Writing back the masked form keeps the stored secret. Any other bullet is refused."""
    flags = mask_flags()
    stored = (current or {}).get('parameters') or {}
    for key, fact in (document.get('parameters') or {}).items():
        if not flags.get(key) or not isinstance(fact, dict):
            continue
        previous = stored.get(key) if isinstance(stored.get(key), dict) else {}
        previous_value = '' if previous.get('value') is None else str(previous.get('value'))
        value = '' if fact.get('value') is None else str(fact.get('value'))
        if previous_value and value == masked_serial(previous_value):
            fact['value'] = previous_value
            evidence = '' if fact.get('evidence') is None else str(fact.get('evidence'))
            previous_evidence = '' if previous.get('evidence') is None else str(previous.get('evidence'))
            if evidence == masked_serial(previous_evidence):
                fact['evidence'] = previous_evidence
        if '•' in str(fact.get('value', '')) or '•' in str(fact.get('evidence', '')):
            raise AttributesInvalid('不能把打码后的值写回')
    return document
