"""Temporary HTTP adapter shared by the still-unmoved routes."""
import re

from flask import current_app, has_request_context, jsonify, request

from inventory.context import Context

REPLAY_HEADER = 'X-Inventory-Replayed'


def context():
    app = current_app
    from inventory.batches.service import merge_attribute_history
    from inventory.recognition.service import enqueue_in_transaction
    # API routes run after app.protect has verified the session (or explicit NO_AUTH mode).
    actor = ('worker' if not has_request_context() else
             'mcp' if request.path.startswith('/api/agent/') else 'web')
    return Context(app.db(), actor=actor, model=app.model_context.model,
                   data_dir=app.model_context.data_dir, photo_exists=app.photo_exists,
                   photo_origin=app.photo_origin, require_user_photo=app.require_user_photo,
                   enqueue_recognition=lambda conn, item_id, retry=False: enqueue_in_transaction(
                       conn, item_id, retry, model=app.model_context.model.name),
                   jobs=app.jobs,
                   showcase_view=getattr(app, 'current_showcase', None),
                   showcase_candidate_view=getattr(app, 'showcase_candidate_view', None),
                   showcase_background=getattr(app, 'showcase_background', None),
                   photo_state=getattr(app, 'showcase_photo_state', None),
                   merge_attribute_history=merge_attribute_history)


def response(result, status=None):
    reply = jsonify(result.value)
    reply.status_code = result.status if status is None else status
    if result.replayed:
        reply.headers[REPLAY_HEADER] = 'true'
    return reply


def install_agent_routes(app):
    """Give every inventory write an agent path, reusing the same handler.

    Dedicated agent commands take precedence (creation, selected-candidate
    commit, recognition). Auth/session endpoints are shared, not inventory writes.
    Run once after all API modules have registered their routes.
    """
    methods = {'POST', 'PUT', 'PATCH', 'DELETE'}

    def shape(path):
        # Parameter names may differ between web and dedicated agent commands.
        return re.sub(r'<([^<>:]+:)?[^<>]+>', lambda m: '<' + (m[1] or '') + '>', path)

    existing = {(shape(rule.rule), method) for rule in app.url_map.iter_rules() for method in rule.methods}
    for rule in list(app.url_map.iter_rules()):
        if (not rule.rule.startswith('/api/') or rule.rule.startswith('/api/agent/')
                or rule.rule in ('/api/login', '/api/logout')):
            continue
        target = '/api/agent/' + rule.rule[len('/api/'):]
        missing = {method for method in rule.methods & methods if (shape(target), method) not in existing}
        if missing:
            app.add_url_rule(target, endpoint='agent.' + rule.endpoint,
                             view_func=app.view_functions[rule.endpoint], methods=sorted(missing),
                             defaults=rule.defaults)
            existing.update((shape(target), method) for method in missing)
