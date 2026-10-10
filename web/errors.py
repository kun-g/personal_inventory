"""One JSON error boundary for routes, framework errors and unexpected failures."""
import sqlite3
import traceback

from flask import jsonify
from werkzeug.exceptions import HTTPException

from inventory.errors import DomainError, ERRORS


_HTTP_CODES = {
    ERRORS[code][0]: code for code in (
        'invalid', 'auth_required', 'forbidden', 'not_found', 'method_not_allowed',
        'invalid_state', 'payload_too_large', 'unsupported_media_type',
        'range_not_satisfiable', 'rate_limited', 'model_unavailable', 'internal',
    )
}
_INTERNAL_MESSAGE = '服务暂时出错，请重试'


def log_exception(logger, label, error):
    # Walk frames directly: format_exception/extract_tb can include exception
    # messages, source lines and locals. Only these three fields are permitted.
    frames = [{'file': frame.f_code.co_filename, 'line': line,
               'function': frame.f_code.co_name}
              for frame, line in traceback.walk_tb(error.__traceback__)]
    logger.error('%s (%s) frames=%s', label, type(error).__name__, frames)


def install(app):
    """Register all error handlers, including legacy response-field compatibility."""
    @app.errorhandler(DomainError)
    def domain_error(error):
        if error.status == 500:
            return unexpected_error(error)
        payload = error.to_dict()
        if error.code == 'location_version_conflict':
            payload['version'] = error.details['current']
        elif error.details and (error.code.startswith(('audit_', 'idle_'))
                                or error.code in ('location_not_empty', 'batch_notes_conflict')):
            payload.update(error.details)
        return jsonify(payload), error.status

    @app.errorhandler(HTTPException)
    def http_error(error):
        status = error.code or 500
        code = _HTTP_CODES.get(status)
        message = error.description
        if status >= 500:
            log_exception(app.logger, 'HTTP request failed', error)
            message = _INTERNAL_MESSAGE
        if code is not None:
            payload = DomainError(code, message).to_dict()
        else:
            # Uncommon framework statuses retain their status and a stable transport
            # code without inventing domain semantics (e.g. http_406, http_502).
            payload = {'error': message, 'code': f'http_{status}',
                       'retry': 'wait' if status >= 500 else 'never', 'details': {}}
        # Preserve protocol headers such as Allow, Content-Range and Retry-After.
        response = error.get_response()
        response.status_code = status
        response.data = app.json.dumps(payload)
        response.content_type = 'application/json'
        return response

    @app.errorhandler(sqlite3.IntegrityError)
    def integrity_error(error):
        return domain_error(DomainError('integrity_conflict', '记录冲突，请刷新后重试'))

    @app.errorhandler(Exception)
    def unexpected_error(error):
        log_exception(app.logger, 'Unhandled request exception', error)
        return jsonify(DomainError('internal', _INTERNAL_MESSAGE).to_dict()), 500
