"""HTTP adapter for item purchase facts and order-line links."""
from flask import jsonify

from inventory.operations import apply
from inventory.purchases.links import (
    DecidePurchaseLink, RecordItemPurchase, RevertItemPurchase, UpdateItemPurchase,
    item_purchases, line_purchases,
)
from inventory.values import identifier
from operation_http import context, json_body, response


def install(app):
    @app.get('/api/items/<item_id>/purchases')
    def get_item_purchases(item_id):
        return jsonify(item_purchases(app.db(), identifier(item_id)))

    @app.post('/api/items/<item_id>/purchases')
    def create_item_purchase(item_id):
        payload = json_body()
        payload['item_id'] = identifier(item_id)
        return response(apply(context(), RecordItemPurchase(payload)))

    @app.put('/api/items/<item_id>/purchases/<purchase_id>')
    def update_item_purchase(item_id, purchase_id):
        payload = json_body()
        payload['item_id'] = identifier(item_id)
        return response(apply(context(), UpdateItemPurchase(payload, target=identifier(purchase_id))))

    @app.post('/api/items/<item_id>/purchases/<purchase_id>/revert')
    def revert_item_purchase(item_id, purchase_id):
        payload = json_body()
        payload['item_id'] = identifier(item_id)
        return response(apply(context(), RevertItemPurchase(payload, target=identifier(purchase_id))))

    @app.post('/api/items/<item_id>/purchase-links')
    def decide_purchase_link(item_id):
        payload = json_body()
        payload['item_id'] = identifier(item_id)
        return response(apply(context(), DecidePurchaseLink(payload)))

    @app.get('/api/purchase-lines/<line_id>/items')
    def purchase_line_items(line_id):
        return jsonify(line_purchases(app.db(), line_id))
