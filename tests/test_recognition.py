import base64
import io
import json
from urllib.error import HTTPError, URLError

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

    monkeypatch.setattr(recognition.urllib.request, 'urlopen', fake)
    assert recognition.vision_json(paths, '测试提示词', 5000) == {'items': []}
    assert len(calls) == 1


@pytest.mark.parametrize('key', [None, '', '  ', 'op://Shared with Grok Bot/CPA/credential'])
def test_missing_or_unresolved_key_never_uses_shell_key(monkeypatch, key):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'wrong-shell-key')
    if key is not None:
        monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', key)
    with pytest.raises(recognition.ModelCallError, match='INVENTORY_ANTHROPIC_API_KEY'):
        recognition.vision_json([], 'prompt')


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

    monkeypatch.setattr(recognition.urllib.request, 'urlopen', fail)
    with pytest.raises(recognition.ModelCallError, match=expected) as caught:
        recognition.vision_json([], 'prompt')
    assert 'private' not in str(caught.value)
    assert 'secret' not in str(caught.value)


@pytest.mark.parametrize('raw', [b'not json', b'\xff', b'null', b'{}', b'{"content": null}',
    b'{"content": []}', b'{"content": [{"type": "text", "text": null}]}'])
def test_malformed_api_response_fails_clearly(monkeypatch, raw):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    monkeypatch.setattr(recognition.urllib.request, 'urlopen', lambda *a, **kw: io.BytesIO(raw))
    with pytest.raises(recognition.ModelCallError, match='云端识别响应'):
        recognition.vision_json([], 'prompt')


def test_non_json_model_text_keeps_existing_diagnostics(monkeypatch):
    monkeypatch.setenv('INVENTORY_ANTHROPIC_API_KEY', 'test-key')
    monkeypatch.setattr(recognition.urllib.request, 'urlopen', lambda *a, **kw:
        response({'content': [{'type': 'text', 'text': 'not JSON'}]}))
    with pytest.raises(recognition.ModelOutputError) as caught:
        recognition.vision_json([], 'prompt')
    assert caught.value.raw == 'not JSON'
