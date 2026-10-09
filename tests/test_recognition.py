import base64
import io
import json
import ssl
import socket
from email.message import Message
from http.client import IncompleteRead, RemoteDisconnected
from urllib.error import HTTPError, URLError
from urllib.response import addinfourl

import pytest

import recognition


def response(value):
    return io.BytesIO(json.dumps(value).encode())


@pytest.mark.parametrize('override', [False, True])
def test_anthropic_request_uses_only_inventory_configuration(tmp_path, monkeypatch, override):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'wrong-shell-key')
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://wrong-shell.invalid')
    monkeypatch.setenv('ANTHROPIC_MODEL', 'wrong-shell-model')
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-inventory-key')
    if override:
        monkeypatch.setenv('INVENTORY_ANTHROPIC_BASE_URL', 'https://inventory-proxy.invalid/')
        monkeypatch.setenv('INVENTORY_VISION_MODEL', 'test-vision-model')
    paths = [tmp_path/'one.preview.jpg', tmp_path/'two.preview.jpg']
    for n, path in enumerate(paths):
        path.write_bytes(f'fake preview {n}'.encode())
    calls = []

    def fake(req, timeout):
        calls.append(req)
        assert timeout == 240
        assert req.get_method() == 'POST'
        assert req.full_url == ('https://inventory-proxy.invalid' if override else 'https://api.concertcalendar.cloud') + '/v1/messages'
        headers = {key.lower(): value for key, value in req.header_items()}
        assert headers['x-api-key'] == 'test-inventory-key'
        assert headers['anthropic-version'] == '2023-06-01'
        assert headers['content-type'] == 'application/json'
        assert 'authorization' not in headers
        body = json.loads(req.data)
        assert body['model'] == ('test-vision-model' if override else 'claude-sonnet-5-5')
        assert body['max_tokens'] == 5000
        assert body['stream'] is False
        assert body['messages'][0]['role'] == 'user'
        content = body['messages'][0]['content']
        assert content[0] == {'type': 'text', 'text': '测试提示词'}
        assert len(content) == 3
        for block, path in zip(content[1:], paths):
            assert block == {'type': 'image', 'source': {
                'type': 'base64', 'media_type': 'image/jpeg',
                'data': base64.b64encode(path.read_bytes()).decode()}}
        return response({'content': [
            {'type': 'thinking', 'thinking': 'ignored'},
            {'type': 'text', 'text': '```json\n{"items":'},
            {'type': 'text', 'text': ' []}\n```'}]})

    monkeypatch.setattr(recognition, '_open', fake)
    assert recognition.vision_json(paths, '测试提示词', 5000) == {'items': []}
    assert len(calls) == 1


@pytest.mark.parametrize('key', [None, '', '  ', 'op://Shared with Grok Bot/CPA/credential'])
def test_missing_or_unresolved_key_never_uses_shell_key(monkeypatch, key):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'wrong-shell-key')
    if key is not None:
        monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', key)
    with pytest.raises(recognition.ModelCallError, match='INVENTORY_ANTHROPIC_API_KEY') as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.retryable is False


@pytest.mark.parametrize('error, expected', [
    (HTTPError('https://private.invalid', 401, 'private secret', {}, None), 'HTTP 401'),
    (HTTPError('https://private.invalid', 429, 'private secret', {}, None), 'HTTP 429'),
    (HTTPError('https://private.invalid', 503, 'private secret', {}, None), 'HTTP 503'),
    (URLError('private secret'), '连接失败或超时'),
    (TimeoutError('private secret'), '连接失败或超时'),
])
def test_http_errors_are_actionable_without_provider_details(monkeypatch, error, expected):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(recognition, '_open', fail)
    with pytest.raises(recognition.ModelCallError, match=expected) as caught:
        recognition.vision_json([], 'prompt')
    assert 'private' not in str(caught.value)
    assert 'secret' not in str(caught.value)


@pytest.mark.parametrize('raw', [b'not json', b'\xff', b'null', b'{}', b'{"content": null}',
    b'{"content": []}', b'{"content": [{"type": "text", "text": null}]}'])
def test_malformed_api_response_fails_clearly(monkeypatch, raw):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    monkeypatch.setattr(recognition, '_open', lambda *a, **kw: io.BytesIO(raw))
    with pytest.raises(recognition.ModelCallError, match='云端识别响应'):
        recognition.vision_json([], 'prompt')


def test_non_json_model_text_keeps_existing_diagnostics(monkeypatch):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    monkeypatch.setattr(recognition, '_open', lambda *a, **kw:
        response({'content': [{'type': 'text', 'text': 'not JSON'}]}))
    with pytest.raises(recognition.ModelOutputError) as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.raw == 'not JSON'


@pytest.mark.parametrize('code', [300, 301, 302, 303, 304, 307, 308, 399])
@pytest.mark.parametrize('target', ['https://other.invalid/messages',
    'http://other.invalid/messages', 'https://api.concertcalendar.cloud/other'])
def test_redirect_never_sends_a_second_request(monkeypatch, isolated_vision_http, code, target):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    # Exercise the production opener/redirect handlers, faking only the wire response.
    monkeypatch.setattr(recognition, '_open', isolated_vision_http)
    calls, bodies = [], []

    def fake(handler, request):
        calls.append(request)
        headers = Message(); headers['Location'] = target
        body = io.BytesIO(b'private provider details'); bodies.append(body)
        reply = addinfourl(body, headers, request.full_url, code)
        reply.msg = 'Redirect'
        return reply

    monkeypatch.setattr(recognition.urllib.request.HTTPSHandler, 'https_open', fake)
    monkeypatch.setattr(recognition.urllib.request.HTTPHandler, 'http_open', fake)
    with pytest.raises(recognition.ModelCallError, match='地址发生重定向，已拒绝发送') as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.retryable is False
    assert len(calls) == 1
    assert calls[0].full_url == 'https://api.concertcalendar.cloud/v1/messages'
    assert calls[0].get_header('X-api-key') == 'test-key'
    assert all(body.closed for body in bodies)


@pytest.mark.parametrize('base', ['http://remote.invalid', 'ftp://remote.invalid',
    'file:///tmp/model', 'remote.invalid', 'https://', 'http://localhost.remote.invalid', 'https://[broken',
    'https://remote.invalid:abc', 'https://remote.invalid:65536', 'https://remote.invalid:-1',
    'https://user:password@remote.invalid', 'https://user@remote.invalid', 'https://@remote.invalid',
    'https://remote.invalid?key=private', 'https://remote.invalid?',
    'https://remote.invalid#private', 'https://remote.invalid#', 'https://remote.invalid/bad path'])
def test_insecure_or_invalid_base_fails_before_reading_photos(monkeypatch, tmp_path, base):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    monkeypatch.setenv('INVENTORY_ANTHROPIC_BASE_URL', base)
    with pytest.raises(recognition.ModelCallError, match='必须使用 https') as caught:
        recognition.vision_json([tmp_path/'must-not-be-read.jpg'], 'prompt')
    assert caught.value.retryable is False


@pytest.mark.parametrize('base', ['https://remote.invalid', 'http://localhost:19876',
    'http://127.0.0.1:19876', 'http://[::1]:19876', 'https://remote.invalid:8443/proxy'])
def test_https_and_loopback_http_configuration_allowed(monkeypatch, base):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    monkeypatch.setenv('INVENTORY_ANTHROPIC_BASE_URL', base)
    calls = []

    def fake(req, timeout):
        calls.append(req.full_url)
        return response({'content': [{'type': 'text', 'text': '{}'}]})

    monkeypatch.setattr(recognition, '_open', fake)
    assert recognition.vision_json([], 'prompt') == {}
    assert calls == [base+'/v1/messages']


@pytest.mark.parametrize('code, retryable', [(400, False), (401, False), (403, False),
    (404, False), (408, True), (413, False), (429, True), (500, True), (503, True)])
def test_http_error_closes_response_and_classifies_retry(monkeypatch, code, retryable):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    body = io.BytesIO(b'private provider details')

    def fail(*args, **kwargs):
        raise HTTPError('https://private.invalid', code, 'private', {}, body)

    monkeypatch.setattr(recognition, '_open', fail)
    with pytest.raises(recognition.ModelCallError, match=f'HTTP {code}') as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.retryable is retryable
    assert body.closed
    assert 'private' not in str(caught.value)


@pytest.mark.parametrize('error', [IncompleteRead(b'private'), RemoteDisconnected('private'),
    ConnectionResetError('private'), ssl.SSLError('private')])
def test_response_read_failure_becomes_retryable_network_error(monkeypatch, error):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')

    class BrokenResponse(io.BytesIO):
        def read(self, *args):
            raise error

    body = BrokenResponse()
    monkeypatch.setattr(recognition, '_open', lambda *a, **kw: body)
    with pytest.raises(recognition.ModelCallError, match='连接失败或超时') as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.retryable is True
    assert body.closed
    assert 'private' not in str(caught.value)


def test_image_size_limit_counts_base64_across_all_photos(monkeypatch, tmp_path):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    paths = [tmp_path/'one.preview.jpg', tmp_path/'two.preview.jpg']
    for path in paths:
        path.write_bytes(b'abc')  # Three raw bytes become four base64 bytes.
    monkeypatch.setattr(recognition, 'MAX_ENCODED_IMAGE_BYTES', 7)
    with pytest.raises(recognition.ModelCallError, match='请手动整理，或分成较小批次重新收集') as caught:
        recognition.vision_json(paths, 'prompt')
    assert caught.value.retryable is False
    monkeypatch.setattr(recognition, 'MAX_ENCODED_IMAGE_BYTES', 8)
    monkeypatch.setattr(recognition, '_open', lambda *a, **kw:
        response({'content': [{'type': 'text', 'text': '{}'}]}))
    assert recognition.vision_json(paths, 'prompt') == {}


@pytest.mark.parametrize('wrapped', [False, True])
def test_certificate_verification_error_is_not_retryable(monkeypatch, wrapped):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    error = ssl.SSLCertVerificationError('private certificate details')

    def fail(*args, **kwargs):
        raise URLError(error) if wrapped else error

    monkeypatch.setattr(recognition, '_open', fail)
    with pytest.raises(recognition.ModelCallError, match='证书校验失败') as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.retryable is False
    assert 'private' not in str(caught.value)


def test_dns_failure_remains_retryable(monkeypatch):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')

    def fail(*args, **kwargs):
        raise URLError(socket.gaierror('private DNS details'))

    monkeypatch.setattr(recognition, '_open', fail)
    with pytest.raises(recognition.ModelCallError, match='连接失败或超时') as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.retryable is True
    assert 'private' not in str(caught.value)


@pytest.mark.parametrize('base', ['http://localhost:19876', 'https://remote.invalid'])
def test_opener_ignores_environment_and_system_proxies(monkeypatch, isolated_vision_http, base):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    monkeypatch.setenv('INVENTORY_ANTHROPIC_BASE_URL', base)
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.invalid:8888')
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.invalid:8888')
    monkeypatch.setattr(recognition.urllib.request, 'getproxies', lambda:
        {'http': 'http://proxy.invalid:8888', 'https': 'http://proxy.invalid:8888'})
    monkeypatch.setattr(recognition.urllib.request, 'proxy_bypass', lambda host: False)
    monkeypatch.setattr(recognition, '_open', isolated_vision_http)
    calls = []

    def fake(handler, request):
        calls.append(request)
        headers = Message(); headers['Content-Type'] = 'application/json'
        reply = addinfourl(response({'content': [{'type': 'text', 'text': '{}'}]}),
            headers, request.full_url, 200)
        reply.msg = 'OK'
        return reply

    monkeypatch.setattr(recognition.urllib.request.HTTPHandler, 'http_open', fake)
    monkeypatch.setattr(recognition.urllib.request.HTTPSHandler, 'https_open', fake)
    assert recognition.vision_json([], 'prompt') == {}
    assert len(calls) == 1
    request = calls[0]
    assert request.host == base.split('://')[1]
    assert request.selector == '/v1/messages'
    assert request.get_header('X-api-key') == 'test-key'
    assert request._tunnel_host is None


@pytest.mark.parametrize('content', ['{"items":[', '{"items":[]}'])
def test_max_tokens_stop_reason_is_reported_even_if_partial_output_is_valid_json(monkeypatch, content):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    monkeypatch.setattr(recognition, '_open', lambda *a, **kw:
        response({'stop_reason': 'max_tokens', 'content': [{'type': 'text', 'text': content}]}))
    with pytest.raises(recognition.ModelCallError, match='截断') as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.retryable is False
