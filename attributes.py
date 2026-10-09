"""Category attribute documents, kept off the items row.

One JSON document per item lives in item_attributes. Item GET, item revert, and
the existing update payload stay unchanged. Schemas are keyed by taxonomy path
and expanded here, so callers never see templates or the source/confidence matrix.
"""
import copy
import hashlib
import json
import re
from pathlib import Path

from flask import abort, jsonify, request

from categories import LEAVES
from operation_receipts import replay

_RAW = json.loads(Path(__file__).with_name('attribute_schemas.json').read_text(encoding='utf-8'))
_KEY = re.compile(r'[a-z][a-z0-9_]{0,31}\Z')
PAIRS = {
    'photo': frozenset({'read', 'inferred'}),
    'datasheet': frozenset({'unverified', 'confirmed'}),
    'user': frozenset({'confirmed'}),
    'record': frozenset({'inferred', 'confirmed'}),
}
EMPTY = {'capabilities': [], 'parameters': {}}
_MAX_CAPABILITIES = 12
_MAX_PARAMETERS = 24


class AttributesInvalid(ValueError):
    pass


def _expand(entry):
    if 'template' in entry:
        base = copy.deepcopy(_RAW['templates'][entry['template']])
        overlay = {key: value for key, value in entry.items() if key != 'template'}
        parameters = dict(base.get('parameters', {}))
        parameters.update(overlay.get('parameters', {}))
        capabilities = overlay.get('capabilities', base.get('capabilities', []))
        entry = {**base, **overlay, 'parameters': parameters, 'capabilities': capabilities}
    parameters = {}
    for key, spec in entry.get('parameters', {}).items():
        if not _KEY.fullmatch(key) or not spec.get('label'):
            raise AttributesInvalid(f'属性模式的参数键无效：{key}')
        parameters[key] = {
            'label': spec['label'],
            'required': bool(spec.get('required', False)),
            'identity': bool(spec.get('identity', False)),
            'capture': spec.get('capture', ''),
        }
    return {'capabilities': list(entry.get('capabilities', [])), 'parameters': parameters}


SCHEMAS = {path: _expand(entry) for path, entry in _RAW['schemas'].items()}
if set(SCHEMAS) - LEAVES:
    raise AttributesInvalid('属性模式引用了分类表中没有的分类：' + '、'.join(sorted(set(SCHEMAS) - LEAVES)))


def schema_for(category):
    schema = SCHEMAS.get(category)
    return copy.deepcopy(schema) if schema else None


def extraction_instructions(category):
    """Prompt fragment for a future recognition pass. Datasheet lookup stays out."""
    schema = schema_for(category)
    if not schema:
        return ''
    lines = [
        f'分类 {category} 只抽取下列属性。只填写照片里看得清的内容，看不清就留空。'
        '不要根据型号查资料补全。每项 source 固定为 photo；文字清晰则 confidence 为 read，否则为 inferred；'
        'evidence 引用看到的原文。',
    ]
    for key, spec in schema['parameters'].items():
        identity = '，身份标识' if spec['identity'] else ''
        lines.append(f'- {key}（{spec["label"]}{identity}）{spec["capture"]}')
    if schema['capabilities']:
        lines.append('能力只能从这些词里选择，并且要在照片或包装文字中出现：' + '、'.join(schema['capabilities']))
    return '\n'.join(lines)


def public_schemas():
    schemas = {}
    for path, schema in SCHEMAS.items():
        schemas[path] = {**copy.deepcopy(schema), 'extraction': extraction_instructions(path)}
    return {
        'confidence_by_source': {source: sorted(values) for source, values in PAIRS.items()},
        'schemas': schemas,
    }


def _blank():
    return {'capabilities': [], 'parameters': {}}


def _fact(raw):
    if not isinstance(raw, dict) or set(raw) - {'value', 'source', 'confidence', 'evidence'}:
        raise AttributesInvalid('每项属性只能包含 value、source、confidence、evidence')
    value = raw.get('value')
    source = raw.get('source')
    confidence = raw.get('confidence')
    evidence = raw.get('evidence', '')
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
        raise AttributesInvalid('属性值需为 1–120 字')
    if source not in PAIRS or confidence not in PAIRS[source]:
        raise AttributesInvalid('来源和置信度不匹配')
    if not isinstance(evidence, str) or len(evidence.strip()) > 300:
        raise AttributesInvalid('证据需为不超过 300 字的文本')
    if source == 'datasheet' and not evidence.strip():
        raise AttributesInvalid('资料来源必须写下证据')
    return {'value': value.strip(), 'source': source, 'confidence': confidence, 'evidence': evidence.strip()}


def normalize_document(category, document, model):
    schema = schema_for(category)
    if schema is None:
        raise AttributesInvalid('该分类还没有属性模式')
    if not isinstance(document, dict) or set(document) - {'capabilities', 'parameters'}:
        raise AttributesInvalid('属性只接受 capabilities 和 parameters')
    if 'capabilities' not in document or 'parameters' not in document:
        raise AttributesInvalid('需要同时给出 capabilities 和 parameters；未给出的部分不会保留')
    capabilities = document['capabilities']
    parameters = document['parameters']
    if not isinstance(capabilities, list) or len(capabilities) > _MAX_CAPABILITIES:
        raise AttributesInvalid('能力最多 12 项')
    if not isinstance(parameters, dict) or len(parameters) > _MAX_PARAMETERS:
        raise AttributesInvalid('参数最多 24 项')
    allowed = set(schema['capabilities'])
    seen = set()
    normalized_capabilities = []
    for raw in capabilities:
        fact = _fact(raw)
        if fact['value'] not in allowed:
            raise AttributesInvalid('只能使用该分类列出的能力')
        if fact['value'] in seen:
            raise AttributesInvalid('能力不能重复')
        seen.add(fact['value'])
        normalized_capabilities.append(fact)
    normalized_parameters = {}
    for key, raw in parameters.items():
        if key not in schema['parameters']:
            raise AttributesInvalid('该分类没有这个参数')
        normalized_parameters[key] = _fact(raw)
    facts = normalized_capabilities + list(normalized_parameters.values())
    if any(fact['source'] == 'datasheet' for fact in facts) and not str(model or '').strip():
        raise AttributesInvalid('型号未确认，不能按资料补属性')
    return {'capabilities': normalized_capabilities, 'parameters': normalized_parameters}


def gap_report(category, document):
    document = document or _blank()
    schema = schema_for(category)
    if schema is None:
        return {
            'has_schema': False,
            'missing': [],
            'optional_missing': [],
            'unknown_keys': sorted(document.get('parameters', {})),
            'unknown_capabilities': sorted(fact.get('value', '') for fact in document.get('capabilities', [])),
        }
    unknown_keys = sorted(key for key in document.get('parameters', {}) if key not in schema['parameters'])
    allowed = set(schema['capabilities'])
    unknown_capabilities = sorted(
        fact.get('value', '') for fact in document.get('capabilities', []) if fact.get('value') not in allowed)
    missing = []
    optional_missing = []
    for key, spec in schema['parameters'].items():
        fact = document.get('parameters', {}).get(key)
        if fact and str(fact.get('value', '')).strip():
            continue
        slot = {'key': key, 'label': spec['label'], 'capture': spec['capture'], 'identity': spec['identity']}
        (missing if spec['required'] else optional_missing).append(slot)
    return {
        'has_schema': True,
        'missing': missing,
        'optional_missing': optional_missing,
        'unknown_keys': unknown_keys,
        'unknown_capabilities': unknown_capabilities,
    }


def matches(document, *, capability='', parameter='', value=''):
    document = document or _blank()
    if capability and not any(fact.get('value') == capability for fact in document.get('capabilities', [])):
        return False
    if parameter and document.get('parameters', {}).get(parameter, {}).get('value') != value:
        return False
    return True


def install(app, body, identifier, now):
    from agent_api import agent_reason

    with app.app_context():
        app.db().executescript('''
        CREATE TABLE IF NOT EXISTS item_attributes(
          item_id TEXT PRIMARY KEY REFERENCES items(id),
          document TEXT NOT NULL, version INTEGER NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS attribute_history(
          id INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
          before_json TEXT, after_json TEXT, reason TEXT NOT NULL, created_at TEXT NOT NULL);
        ''')
        app.db().commit()

    def stored(conn, item_id):
        row = conn.execute('SELECT document, version FROM item_attributes WHERE item_id=?', (item_id,)).fetchone()
        if not row:
            return _blank(), 0
        return json.loads(row['document']), row['version']

    def item_row(conn, item_id):
        row = conn.execute(
            'SELECT id, name, model, category, location_id, condition, identity FROM items WHERE id=?',
            (item_id,)).fetchone()
        if not row:
            abort(404, '物品不存在')
        return row

    def history_rows(conn, item_id):
        rows = conn.execute(
            'SELECT id, before_json, after_json, reason, created_at FROM attribute_history WHERE item_id=? ORDER BY id DESC',
            (item_id,))
        result = []
        for row in rows:
            result.append({
                'id': row['id'],
                'reason': row['reason'],
                'created_at': row['created_at'],
                'before': json.loads(row['before_json']) if row['before_json'] else None,
                'after': json.loads(row['after_json']) if row['after_json'] else None,
            })
        return result

    def view(conn, item, document, version, history_id=None):
        payload = {
            'item_id': item['id'],
            'name': item['name'],
            'model': item['model'],
            'category': item['category'],
            'location_id': item['location_id'],
            'condition': item['condition'],
            'identity': item['identity'],
            'version': version,
            'document': document,
            'history': history_rows(conn, item['id']),
            **gap_report(item['category'], document),
        }
        if history_id is not None:
            payload['history_id'] = history_id
        return payload

    def record(conn, item_id, before, after, reason):
        before_json = None if before is None else json.dumps(before, ensure_ascii=False, sort_keys=True)
        after_json = None if after is None else json.dumps(after, ensure_ascii=False, sort_keys=True)
        return conn.execute(
            'INSERT INTO attribute_history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
            (item_id, before_json, after_json, reason, now())).lastrowid

    @app.get('/api/attribute-schemas')
    def attribute_schemas():
        return jsonify(public_schemas())

    @app.get('/api/items/<item_id>/attributes')
    def get_attributes(item_id):
        conn = app.db()
        item = item_row(conn, identifier(item_id))
        document, version = stored(conn, item['id'])
        return jsonify(view(conn, item, document, version))

    @app.get('/api/attributes/search')
    def search_attributes():
        capability = request.args.get('capability', '').strip()
        category = request.args.get('category', '').strip()
        parameter = request.args.get('parameter', '').strip()
        value = request.args.get('value', '').strip()
        if bool(parameter) != bool(value):
            abort(400, '参数筛选需要同时给出 parameter 和 value')
        if not capability and not category and not parameter:
            abort(400, '请至少给出能力、分类或参数')
        matches_found = []
        conn = app.db()
        rows = conn.execute('''SELECT i.id, i.name, i.model, i.category, i.location_id, i.condition, i.identity,
            a.document FROM items i LEFT JOIN item_attributes a ON a.item_id=i.id ORDER BY i.created_at DESC''')
        for row in rows:
            if category and row['category'] != category:
                continue
            document = json.loads(row['document']) if row['document'] else _blank()
            if not matches(document, capability=capability, parameter=parameter, value=value):
                continue
            matches_found.append({
                'id': row['id'], 'name': row['name'], 'model': row['model'], 'category': row['category'],
                'location_id': row['location_id'], 'condition': row['condition'], 'identity': row['identity'],
                'document': document, **gap_report(row['category'], document),
            })
        return jsonify(matches=matches_found)

    def apply_attributes(item_id, payload, reason):
        item_id = identifier(item_id)
        operation_id = identifier(payload.get('operation_id'))
        version = payload.get('version')
        if type(version) is not int or version < 0:
            abort(400, '版本号无效')
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, 'attributes', item_id, digest)
            if previous is not None:
                return previous
            item = item_row(conn, item_id)
            current, current_version = stored(conn, item_id)
            if version != current_version:
                abort(409, '属性已被修改，请重新查看')
            try:
                document = normalize_document(item['category'], payload.get('document'), item['model'])
            except AttributesInvalid as exc:
                abort(400, str(exc))
            before = None if current_version == 0 else current
            history_id = record(conn, item_id, before, document, reason)
            stored_json = json.dumps(document, ensure_ascii=False, sort_keys=True)
            if current_version == 0:
                conn.execute('INSERT INTO item_attributes(item_id,document,version,updated_at) VALUES(?,?,?,?)',
                             (item_id, stored_json, 1, now()))
            else:
                updated = conn.execute(
                    'UPDATE item_attributes SET document=?, version=?, updated_at=? WHERE item_id=? AND version=?',
                    (stored_json, current_version + 1, now(), item_id, current_version))
                if updated.rowcount != 1:
                    abort(409, '属性已被修改，请重新查看')
            result = view(conn, item, document, current_version + 1, history_id)
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'attributes', item_id, digest, json.dumps(result, ensure_ascii=False), now()))
        return result

    @app.put('/api/agent/items/<item_id>/attributes')
    def set_attributes(item_id):
        payload = body()
        return jsonify(apply_attributes(item_id, payload, agent_reason(payload.get('reason', ''))))

    @app.post('/api/agent/items/<item_id>/attributes/revert')
    def revert_attributes(item_id):
        payload = body()
        item_id = identifier(item_id)
        operation_id = identifier(payload.get('operation_id'))
        reason = agent_reason(payload.get('reason', ''))
        version = payload.get('version')
        history_id = payload.get('history_id')
        if type(version) is not int or version < 1 or type(history_id) is not int or history_id < 1:
            abort(400, '版本号或历史编号无效')
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, 'attributes_revert', item_id, digest)
            if previous is not None:
                return jsonify(previous)
            item = item_row(conn, item_id)
            current, current_version = stored(conn, item_id)
            if version != current_version:
                abort(409, '属性已被修改，请重新查看')
            history = conn.execute(
                'SELECT * FROM attribute_history WHERE id=? AND item_id=?', (history_id, item_id)).fetchone()
            if not history:
                abort(404, '该物品没有这条属性历史')
            restored = json.loads(history['before_json']) if history['before_json'] else None
            if restored is not None:
                try:
                    restored = normalize_document(item['category'], restored, item['model'])
                except AttributesInvalid as exc:
                    abort(400, str(exc))
            new_id = record(conn, item_id, current, restored, reason)
            if restored is None:
                deleted = conn.execute('DELETE FROM item_attributes WHERE item_id=? AND version=?', (item_id, version))
                if deleted.rowcount != 1:
                    abort(409, '属性已被修改，请重新查看')
                new_version = 0
                document = _blank()
            else:
                stored_json = json.dumps(restored, ensure_ascii=False, sort_keys=True)
                updated = conn.execute(
                    'UPDATE item_attributes SET document=?, version=?, updated_at=? WHERE item_id=? AND version=?',
                    (stored_json, version + 1, now(), item_id, version))
                if updated.rowcount != 1:
                    abort(409, '属性已被修改，请重新查看')
                new_version = version + 1
                document = restored
            result = view(conn, item, document, new_version, new_id)
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'attributes_revert', item_id, digest, json.dumps(result, ensure_ascii=False), now()))
        return jsonify(result)
