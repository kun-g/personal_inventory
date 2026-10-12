"""Temporary HTTP adapter shared by the still-unmoved routes."""
from functools import wraps

from flask import current_app, g, has_request_context, jsonify, request

from inventory.context import Context
from inventory.errors import DomainError

REPLAY_HEADER = 'X-Inventory-Replayed'
ACTOR_HEADER = 'X-Inventory-Actor'


def json_body():
    """The established strict object parser used by receipted HTTP commands."""
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise DomainError('invalid', '需要 JSON 对象')
    return value


def actor():
    """Audit provenance, not authentication; legacy forwarding pins MCP identity.

    The existing X-Inventory-Client: web mutation guard remains independent.
    HTTP callers can claim web/mcp, never local cli/worker identities.
    """
    if not has_request_context():
        return 'worker'
    return getattr(g, 'inventory_actor', None) or (
        'mcp' if request.headers.get(ACTOR_HEADER, '').strip().lower() == 'mcp' else 'web')


def context():
    app = current_app
    from inventory.batches.service import merge_attribute_history
    from inventory.items.attribute_schema import mask_agent_batch
    from inventory.recognition.service import enqueue_in_transaction

    def present(actor, value):
        return mask_agent_batch(value) if actor == 'mcp' else value

    # API routes run after app.protect has verified the session (or explicit NO_AUTH mode).
    return Context(app.db(), actor=actor(), model=app.model_context.model,
                   data_dir=app.model_context.data_dir, photo_exists=app.photo_exists,
                   photo_origin=app.photo_origin, require_user_photo=app.require_user_photo,
                   enqueue_recognition=lambda conn, item_id, retry=False: enqueue_in_transaction(
                       conn, item_id, retry, model=app.model_context.model.name),
                   jobs=app.jobs,
                   showcase_view=getattr(app, 'current_showcase', None),
                   showcase_candidate_view=getattr(app, 'showcase_candidate_view', None),
                   showcase_background=getattr(app, 'showcase_background', None),
                   photo_state=getattr(app, 'showcase_photo_state', None),
                   merge_attribute_history=merge_attribute_history,
                   present=present)


def response(result, status=None):
    reply = jsonify(result.value)
    reply.status_code = result.status if status is None else status
    if result.replayed:
        reply.headers[REPLAY_HEADER] = 'true'
    return reply


def install_agent_routes(app):
    """Retain legacy aliases for one version, forwarding to canonical handlers.

    Old clients send only the web mutation guard. Pin their actor even if they
    additionally claim web in the new header; forwarding must not weaken rules.
    Run once after all API modules have registered their canonical routes.
    """
    methods = {'POST', 'PUT', 'PATCH', 'DELETE'}

    def forward(view):
        @wraps(view)
        def legacy(**kwargs):
            g.inventory_actor = 'mcp'
            return view(**kwargs)
        return legacy

    for rule in list(app.url_map.iter_rules()):
        if (not rule.rule.startswith('/api/') or rule.rule.startswith('/api/agent/')
                or rule.rule in ('/api/login', '/api/logout')):
            continue
        target = '/api/agent/' + rule.rule[len('/api/'):]
        retained = rule.methods & methods
        if rule.rule == '/api/operations/<operation_id>':
            retained = {'GET'}
        if retained:
            app.add_url_rule(target, endpoint='agent.' + rule.endpoint,
                             view_func=forward(app.view_functions[rule.endpoint]), methods=sorted(retained),
                             defaults=rule.defaults)
