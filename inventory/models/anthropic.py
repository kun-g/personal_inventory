"""Anthropic Messages transport, using only inventory-specific configuration."""
import base64
import json
import os
import urllib.request
from http.client import HTTPException
from ssl import SSLCertVerificationError
from urllib.error import HTTPError
from urllib.parse import urlsplit
from inventory.models.errors import ModelError

MODEL = 'claude-sonnet-5-5'
MAX_ENCODED_IMAGE_BYTES = 20 * 1024 * 1024

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(request, timeout):
    # Only use the configured API endpoint, without implicit system/environment proxies.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout)


class AnthropicVisionModel:
    def __init__(self, *, model=None, timeout=None, thinking=None):
        # None keeps recognition on INVENTORY_VISION_MODEL and the long request budget.
        self._model = model
        self._timeout = timeout
        # None omits the field so recognition, batches, and attributes stay unchanged.
        self._thinking = thinking

    @property
    def name(self):
        if self._model:
            return self._model
        return os.environ.get('INVENTORY_VISION_MODEL', '').strip() or MODEL

    def _credentials(self):
        api_key = os.environ.get('INVENTORY_ANTHROPIC_API_KEY', '').strip()
        if not api_key or api_key.startswith('op://'):
            raise ModelError('not_configured', retryable=False)
        base = (os.environ.get('INVENTORY_ANTHROPIC_BASE_URL', '').strip()
                or 'https://api.concertcalendar.cloud').rstrip('/')
        try:
            url = urlsplit(base)
            url.port  # Validate the port's syntax and range before reading photos.
            allowed = (bool(url.hostname) and url.username is None and url.password is None
                and '?' not in base and '#' not in base and not any(c.isspace() for c in base)
                and (url.scheme == 'https' or
                    (url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1'))))
        except ValueError:
            allowed = False
        if not allowed:
            raise ModelError('invalid_url', retryable=False)
        return api_key, base

    def _request(self, payload, api_key, base):
        req = urllib.request.Request(base + '/v1/messages', data=json.dumps(payload).encode(),
            headers={'Content-Type': 'application/json', 'x-api-key': api_key, 'anthropic-version': '2023-06-01'})
        try:
            # Non-streaming responses include the entire generation wait. Preserve
            # the small-request floor; allow 30 tokens/s plus 60s for input work.
            # A caller-supplied timeout (live hints) replaces that budget.
            timeout = self._timeout if self._timeout is not None else max(240, 60 + payload['max_tokens'] / 30)
            with _open(req, timeout=timeout) as response:
                message = json.load(response)
        except HTTPError as exc:
            exc.close()
            if 300 <= exc.code < 400:
                raise ModelError('redirect', retryable=False) from None
            retryable = not (400 <= exc.code < 500 and exc.code not in (408, 429))
            raise ModelError(f'http_{exc.code}', retryable=retryable) from None
        except (OSError, HTTPException) as exc:
            if isinstance(getattr(exc, 'reason', exc), SSLCertVerificationError):
                raise ModelError('certificate', retryable=False) from None
            raise ModelError('timeout' if isinstance(getattr(exc, 'reason', exc), TimeoutError) else 'network') from None
        except (ValueError, UnicodeError):
            raise ModelError('invalid_response') from None
        if isinstance(message, dict) and message.get('stop_reason') == 'max_tokens':
            raise ModelError('truncated', retryable=False)
        try:
            blocks = message['content']
            if not isinstance(blocks, list):
                raise TypeError
            result = ''.join(block['text'] for block in blocks if block['type'] == 'text').strip()
            if not result:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ModelError('empty_response') from None
        return result

    def complete(self, images, prompt, *, max_tokens):
        paths = images
        api_key, base = self._credentials()
        content = [{'type': 'text', 'text': prompt}]
        image_bytes = 0
        for path in paths:
            encoded = base64.b64encode(path.read_bytes()).decode()
            image_bytes += len(encoded)
            if image_bytes > MAX_ENCODED_IMAGE_BYTES:
                raise ModelError('image_limit', retryable=False)
            content.append({'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': encoded}})
        payload = {'model': self.name, 'messages': [{'role': 'user', 'content': content}],
                   'max_tokens': max_tokens, 'temperature': 0.1, 'stream': False}
        if self._thinking is not None:
            payload['thinking'] = self._thinking
        return self._request(payload, api_key, base)

    def complete_content(self, blocks, *, system='', max_tokens=4000):
        """One Messages call whose content blocks are already text and images."""
        api_key, base = self._credentials()
        if not isinstance(blocks, list) or not blocks:
            raise ModelError('invalid_output', retryable=False)
        image_bytes = 0
        for block in blocks:
            source = block.get('source') if isinstance(block, dict) else None
            if isinstance(source, dict) and source.get('type') == 'base64':
                image_bytes += len(source.get('data') or '')
                if image_bytes > MAX_ENCODED_IMAGE_BYTES:
                    raise ModelError('image_limit', retryable=False)
        payload = {'model': self.name, 'messages': [{'role': 'user', 'content': blocks}],
                   'max_tokens': max_tokens, 'temperature': 0.1, 'stream': False}
        if system:
            payload['system'] = system
        if self._thinking is not None:
            payload['thinking'] = self._thinking
        return self._request(payload, api_key, base)
