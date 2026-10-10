"""Compatibility HTTP endpoints; all agent mutations use the inventory pipeline."""
import json
from flask import jsonify
from inventory.errors import DomainError
from inventory.values import identifier
from inventory.operations import apply
from inventory.items.service import AgentCreateItem, RevertItem, RequestRecognition
from inventory.batches.service import AgentCollectBatch, CommitCandidates
from operation_http import context, response


def install(app, transaction_item, validate_item, item_dict, body, now):
    @app.get('/api/agent/operations/<operation_id>')
    def agent_operation(operation_id):
        row = app.db().execute('SELECT kind,result FROM operations WHERE id=?', (identifier(operation_id),)).fetchone()
        if not row:
            raise DomainError('not_found', '操作尚未提交')
        return jsonify(kind=row['kind'], result=json.loads(row['result']))

    @app.post('/api/agent/items')
    def agent_create_item():
        return response(apply(context(), AgentCreateItem(body())))

    @app.post('/api/agent/batches')
    def agent_collect_photos():
        return response(apply(context(), AgentCollectBatch(body())))

    @app.post('/api/agent/batches/<batch_id>/commit')
    def agent_commit_candidates(batch_id):
        return response(apply(context(), CommitCandidates(body(), target=identifier(batch_id))))

    @app.post('/api/items/<item_id>/revert')
    def revert_item(item_id):
        return response(apply(context(), RevertItem(body(), target=identifier(item_id))))

    @app.post('/api/agent/items/<item_id>/recognition')
    def agent_start_recognition(item_id):
        return response(apply(context(), RequestRecognition(body(), target=identifier(item_id))))
