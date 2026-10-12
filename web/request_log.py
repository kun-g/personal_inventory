"""One JSON line per HTTP response. Bodies, cookies and passwords stay out."""
import hashlib
import re
import time

from flask import g, request

from inventory.activity import append, compact_request, path_template
from inventory.values import identifier
from inventory.errors import DomainError


_CLIENT = re.compile(r'[A-Za-z0-9._-]{1,24}')


def install(app):
    @app.before_request
    def _started():
        g.activity_started = time.perf_counter()

    @app.after_request
    def _logged(response):
        try:
            _write(app, response)
        except Exception:
            pass
        return response


def _write(app, response):
    rule = request.url_rule.rule if request.url_rule is not None else ''
    path = path_template(rule, request.path)
    started = getattr(g, 'activity_started', None)
    elapsed = int(round((time.perf_counter() - started) * 1000)) if started is not None else 0
    length = request.content_length
    record = {
        'method': request.method,
        'path': path,
        'status': response.status_code,
        'ms': elapsed,
        'bytes_in': length if isinstance(length, int) and length >= 0 else 0,
    }
    recording_id = _recording_id()
    if recording_id:
        record['recording_id'] = recording_id
    if not compact_request(path):
        record['bytes_out'] = _response_bytes(response)
        session_hash = _session_hash(app)
        if session_hash:
            record['session'] = session_hash
        client = _client()
        if client:
            record['client'] = client
    append(app.config['DATA_DIR'], 'requests', record)


def _recording_id():
    view = request.view_args or {}
    found = view.get('recording_id')
    if not found and request.path == '/api/live/hints' and _form_already_parsed():
        # The view already parsed this body. Do not open a rejected upload here:
        # 401, 403 and 429 leave the multipart unread.
        found = request.form.get('recording_id') or ''
    if not found:
        return ''
    try:
        return identifier(found)
    except DomainError:
        return ''


def _form_already_parsed():
    # Werkzeug stores the parsed body on the request. Touching `form` would read it.
    return 'form' in request.__dict__


def _response_bytes(response):
    length = response.calculate_content_length()
    if isinstance(length, int) and length >= 0:
        return length
    header = response.headers.get('Content-Length')
    if isinstance(header, str) and header.isdigit():
        return int(header)
    return 0


def _session_hash(app):
    cookie = request.cookies.get(app.config.get('SESSION_COOKIE_NAME', 'session'), '')
    if not cookie:
        return ''
    return hashlib.sha256(cookie.encode()).hexdigest()[:16]


def _client():
    value = request.headers.get('X-Inventory-Client', '')
    if _CLIENT.fullmatch(value or ''):
        return value
    return ''
