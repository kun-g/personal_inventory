"""Structured domain errors: a code an agent can branch on plus a human message.

Every code maps to one HTTP status and one retry hint (ADR-0003):
never = stop and report; refresh = re-read, then decide; wait = back off and
retry unchanged; same = retry immediately with the same operation_id.
"""

# code: (HTTP status, retry hint)
ERRORS = {
    'invalid': (400, 'never'),
    'invalid_isbn': (400, 'never'),
    'location_missing': (400, 'never'),
    'auth_required': (401, 'never'),
    'forbidden': (403, 'never'),
    'not_found': (404, 'never'),
    'method_not_allowed': (405, 'never'),
    'version_conflict': (409, 'refresh'),
    'operation_reused': (409, 'never'),
    'id_taken': (409, 'never'),
    'already_linked': (409, 'never'),
    'busy': (409, 'wait'),
    'invalid_state': (409, 'never'),
    'integrity_conflict': (409, 'refresh'),
    'location_cycle': (409, 'refresh'),
    'location_parent_missing': (409, 'refresh'),
    'location_code_conflict': (409, 'refresh'),
    'location_version_conflict': (409, 'refresh'),
    'system_location': (409, 'refresh'),
    'location_not_empty': (409, 'refresh'),
    'location_deleted': (409, 'refresh'),
    'batch_notes_conflict': (409, 'refresh'),

    'quantity_precision': (409, 'never'),
    'stock_committed': (409, 'refresh'),
    'not_on_hand': (409, 'refresh'),
    'quantity_unconfirmed': (409, 'refresh'),
    'unit_mismatch': (400, 'never'),
    'insufficient_available': (409, 'refresh'),
    'invalid_quantity': (409, 'never'),
    'location_archived': (409, 'refresh'),
    'same_location': (400, 'never'),
    'item_exists': (409, 'never'),
    'audit_invalid': (400, 'never'),
    'audit_not_auditable': (400, 'never'),
    'audit_stale': (409, 'refresh'),
    'audit_observation_used': (409, 'never'),
    'audit_revert_conflict': (409, 'refresh'),
    'audit_not_latest': (409, 'refresh'),
    'audit_finding_closed': (409, 'refresh'),
    'audit_place_conflict': (409, 'refresh'),
    'idle_already_settled': (409, 'never'),
    'idle_not_candidate': (409, 'refresh'),

    'not_ready': (409, 'wait'),
    'payload_too_large': (413, 'never'),
    'unsupported_media_type': (415, 'never'),
    'range_not_satisfiable': (416, 'never'),
    'rate_limited': (429, 'wait'),
    'model_unavailable': (503, 'wait'),
    'model_rejected': (503, 'never'),
    'transport_unavailable': (503, 'wait'),
    'storage_unavailable': (503, 'wait'),
    'photo_download_rejected': (400, 'never'),
    'preview_failed': (422, 'never'),
    'showcase_failed': (422, 'never'),
    'internal': (500, 'same'),
}

# Existing default messages are part of the compatibility contract too.
BAD_REQUEST_MESSAGE = ('The browser (or proxy) sent a request that this server '
                       'could not understand.')
NOT_FOUND_MESSAGE = ('The requested URL was not found on the server. If you entered the URL '
                     'manually please check your spelling and try again.')


class DomainError(Exception):
    def __init__(self, code, message, *, details=None):
        if code not in ERRORS:
            raise ValueError(f'unknown error code: {code}')
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def status(self):
        return ERRORS[self.code][0]

    @property
    def retry(self):
        return ERRORS[self.code][1]

    def to_dict(self):
        """`error` keeps its old meaning so existing clients need no change."""
        return {'error': self.message, 'code': self.code, 'retry': self.retry,
                'details': self.details}
