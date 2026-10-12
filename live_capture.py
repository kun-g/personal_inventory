"""HTTP adapter for one-frame live hints. Frames are not stored."""
import uuid

from flask import jsonify, request, session

from inventory.live.gate import HintGate
from inventory.live.model import HINT_TIMEOUT_SECONDS, configured_live_model
from inventory.live.service import MAX_HINT_BYTES, describe


def install(app):
    app.live_gate = HintGate()
    app.live_model = configured_live_model()
    app.live_timeout = HINT_TIMEOUT_SECONDS

    def session_key():
        key = session.get('live_session')
        if not isinstance(key, str) or len(key) < 8:
            key = uuid.uuid4().hex
            session['live_session'] = key
        return key

    @app.post('/api/live/hints')
    def live_hint():
        key = session_key()
        generation = app.live_gate.acquire(key)
        try:
            upload = request.files.get('frame')
            data = upload.read(MAX_HINT_BYTES + 1) if upload is not None else b''
            context = request.form.get('context') or ''
            return jsonify(describe(
                app.db(), data, model=app.live_model, timeout=app.live_timeout, context=context))
        finally:
            app.live_gate.release(key, generation)
