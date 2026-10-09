"""Thin HTTP adapters for consumable projections and actions."""
from flask import jsonify, request

from inventory.errors import DomainError
from inventory.items.consumables import ConsumableAction, list_consumables
from inventory.operations import apply
from operation_http import context as operation_context, response as operation_response


def install(app, now, body):
    @app.get('/api/consumables')
    def consumables():
        try:
            horizon = int(request.args.get('days', '30'))
        except (TypeError, ValueError):
            raise DomainError('invalid', 'days 必须是 1–365 的整数') from None
        result = list_consumables(app.db(), horizon=horizon,
                                  mode=request.args.get('filter', 'attention'),
                                  category=request.args.get('category', '').strip())
        return jsonify(generated_at=now(), **result)

    @app.post('/api/consumables/<item_id>/actions')
    def consumable_action(item_id):
        return operation_response(apply(operation_context(), ConsumableAction(body(), target=item_id)))
