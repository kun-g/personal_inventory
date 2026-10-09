"""Temporary HTTP adapter shared by the still-unmoved routes."""
from flask import current_app, has_request_context, jsonify, request

from inventory.context import Context

REPLAY_HEADER = 'X-Inventory-Replayed'


def context():
    app = current_app
    # API routes run after app.protect has verified the session (or explicit NO_AUTH mode).
    actor = ('worker' if not has_request_context() else
             'mcp' if request.path.startswith('/api/agent/') else 'web')
    return Context(app.db(), actor=actor, photo_exists=app.photo_exists,
                   photo_origin=app.photo_origin, require_user_photo=app.require_user_photo,
                   enqueue_recognition=app.enqueue_recognition_in_transaction,
                   notifications={'recognition': app.wake_recognition,
                                  'batches': app.wake_batches, 'showcase': app.wake_showcases},
                   showcase_view=getattr(app, 'current_showcase', None),
                   showcase_candidate_view=getattr(app, 'showcase_candidate_view', None),
                   showcase_background=getattr(app, 'showcase_background', None),
                   photo_state=getattr(app, 'showcase_photo_state', None))


def response(result, status=None):
    reply = jsonify(result.value)
    reply.status_code = result.status if status is None else status
    if result.replayed:
        reply.headers[REPLAY_HEADER] = 'true'
    return reply
