"""Shared operation receipts and item undo; legacy URLs are installed centrally."""
import json
from flask import jsonify
from inventory.errors import DomainError
from inventory.values import identifier
from inventory.operations import apply
from inventory.items.service import RevertItem
from operation_http import context, response


def install(app, transaction_item, validate_item, item_dict, body, now):
    @app.get('/api/operations/<operation_id>')
    def operation(operation_id):
        row = app.db().execute('SELECT kind,result FROM operations WHERE id=?', (identifier(operation_id),)).fetchone()
        if not row:
            raise DomainError('not_found', '操作尚未提交')
        return jsonify(kind=row['kind'], result=json.loads(row['result']))

    @app.post('/api/items/<item_id>/revert')
    def revert_item(item_id):
        return response(apply(context(), RevertItem(body(), target=identifier(item_id))))
