"""Safe model failures and durable envelopes in the existing task error field."""
import json
from pathlib import Path
from inventory.errors import DomainError

MESSAGES = json.loads(Path(__file__).with_name('messages.json').read_text(encoding='utf-8'))
FEEDBACK_SUFFIX = '原建议与修改意见已保留，可重试或手动修改。'


def message_for(reason):
    if reason.startswith('http_') and reason[5:].isdigit():
        return MESSAGES['http'].format(status=reason[5:])
    return MESSAGES.get(reason, MESSAGES['unknown'])


class ModelError(DomainError):
    def __init__(self, reason, *, retryable=True):
        super().__init__('model_unavailable' if retryable else 'model_rejected',
                         message_for(reason), details={'reason': reason})
        # Both public guidance and the runner honor this provider decision; batch
        # attempt limits remain a separate policy, so single recognition still stops.
        self.retryable = retryable


def failure(exc):
    if isinstance(exc, DomainError):
        return exc
    if isinstance(exc, FileNotFoundError):
        return DomainError('not_ready', MESSAGES['preview'], details={'reason': 'preview'})
    return ModelError('unknown')


def encode_failure(exc, *, feedback=False):
    value = failure(exc).to_dict()
    if feedback:
        value['error'] += FEEDBACK_SUFFIX
        value['details'] = {**value['details'], 'feedback': True}
    return json.dumps(value, ensure_ascii=False)


def public_failure(value):
    """Keep old plain-text rows readable; new rows expose code/retry/details."""
    result = dict(value)
    raw = result.get('error')
    if not isinstance(raw, str):
        return result
    try:
        envelope = json.loads(raw)
    except (ValueError, TypeError):
        return result
    if isinstance(envelope, dict) and all(k in envelope for k in ('error', 'code', 'retry', 'details')):
        result.update(error=envelope['error'], error_code=envelope['code'],
                      retry=envelope['retry'], details=envelope['details'])
    return result
