"""Attribute HTTP adapter; pure rules are re-exported for existing callers."""
import json

from flask import abort, jsonify, request
from inventory.items.attributes import RevertAttributes, SetAttributes
from inventory.operations import apply
from operation_http import context as operation_context, response as operation_response
from inventory.items.attribute_schema import (
    PAIRS, EXTRACTION_SOURCES, CONSUMABLE_CATEGORY, CONSUMABLE_KEYS,
    EMPTY, AttributesInvalid, SCHEMAS, schema_for,
    extraction_prompt, extraction_instructions, public_schemas, threshold_parts,
    consumable_value_ok, consumable_traits, source_texts, accept_extraction,
    normalize_document, gap_report, matches, masked_serial,
    mask_flags, mask_document, keep_masked_originals, empty_document,
)


def reveal_requested():
    return request.args.get('reveal', '').strip().lower() in {'1', 'true', 'yes'}


def present_document(document, *, reveal):
    return document if reveal else mask_document(document)


def install(app, body, identifier, now=None):
    with app.app_context():
        from inventory.migrations.item_restorations import migrate
        migrate(app.db())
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
            return empty_document(), 0
        return json.loads(row['document']), row['version']

    def item_row(conn, item_id):
        row = conn.execute(
            'SELECT id, name, model, category, location_id, condition, identity FROM items WHERE id=?',
            (item_id,)).fetchone()
        if not row:
            abort(404, '物品不存在')
        return row

    def history_rows(conn, item_id, *, reveal):
        rows = conn.execute(
            'SELECT id, before_json, after_json, reason, created_at FROM attribute_history WHERE item_id=? ORDER BY id DESC',
            (item_id,))
        result = []
        for row in rows:
            before = json.loads(row['before_json']) if row['before_json'] else None
            after = json.loads(row['after_json']) if row['after_json'] else None
            result.append({
                'id': row['id'],
                'reason': row['reason'],
                'created_at': row['created_at'],
                'before': present_document(before, reveal=reveal) if before is not None else None,
                'after': present_document(after, reveal=reveal) if after is not None else None,
            })
        return result

    def view(conn, item, document, version, *, reveal):
        return {
            'item_id': item['id'],
            'name': item['name'],
            'model': item['model'],
            'category': item['category'],
            'location_id': item['location_id'],
            'condition': item['condition'],
            'identity': item['identity'],
            'version': version,
            'document': present_document(document, reveal=reveal),
            'history': history_rows(conn, item['id'], reveal=reveal),
            **gap_report(item['category'], document),
        }

    @app.get('/api/attribute-schemas')
    def attribute_schemas():
        return jsonify(public_schemas())

    @app.get('/api/items/<item_id>/attributes')
    def get_attributes(item_id):
        conn = app.db()
        item = item_row(conn, identifier(item_id))
        document, version = stored(conn, item['id'])
        return jsonify(view(conn, item, document, version, reveal=reveal_requested()))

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
        reveal = reveal_requested()
        matches_found = []
        conn = app.db()
        rows = conn.execute('''SELECT i.id, i.name, i.model, i.category, i.location_id, i.condition, i.identity,
            a.document FROM items i LEFT JOIN item_attributes a ON a.item_id=i.id ORDER BY i.created_at DESC''')
        for row in rows:
            if category and row['category'] != category:
                continue
            document = json.loads(row['document']) if row['document'] else empty_document()
            if not matches(document, capability=capability, parameter=parameter, value=value):
                continue
            matches_found.append({
                'id': row['id'], 'name': row['name'], 'model': row['model'], 'category': row['category'],
                'location_id': row['location_id'], 'condition': row['condition'], 'identity': row['identity'],
                'document': present_document(document, reveal=reveal), **gap_report(row['category'], document),
            })
        return jsonify(matches=matches_found)

    def write_attributes(item_id):
        return operation_response(apply(operation_context(), SetAttributes(body(), target=item_id)))

    def revert(item_id):
        return operation_response(apply(operation_context(), RevertAttributes(body(), target=item_id)))

    app.add_url_rule('/api/items/<item_id>/attributes', 'set_user_attributes', write_attributes, methods=['PUT'])
    app.add_url_rule('/api/agent/items/<item_id>/attributes', 'set_agent_attributes', write_attributes, methods=['PUT'])
    app.add_url_rule('/api/items/<item_id>/attributes/revert', 'revert_user_attributes', revert, methods=['POST'])
    app.add_url_rule('/api/agent/items/<item_id>/attributes/revert', 'revert_agent_attributes', revert, methods=['POST'])
