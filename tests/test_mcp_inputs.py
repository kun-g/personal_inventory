"""Photo-input security regressions. All HTTP and DNS responses are controlled."""
import base64
import os
from pathlib import Path
import socket
import time

import anyio
import httpx
import pytest

from inventory_mcp import InventoryClient, InventoryError, PhotoSource, configuration

ASYNC_HTTP_CLIENT = httpx.AsyncClient


def upload(client, **source):
    return anyio.run(client.upload, PhotoSource(**source))


@pytest.fixture
def photo_http(tmp_path, monkeypatch):
    def inventory(request):
        if request.url.path == '/api/session':
            return httpx.Response(200, json={'authenticated': True})
        if request.url.path == '/api/locations':
            return httpx.Response(200, json=[{'id': 'test-location', 'archived': 0}])
        return httpx.Response(200, json={'id': 'a' * 64 + '.preview.jpg'})
    client = InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(inventory))
    requests = []
    responses = []
    def handler(request):
        requests.append(request)
        return responses.pop(0) if responses else httpx.Response(200, content=b'photo')
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: ASYNC_HTTP_CLIENT(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))])
    yield client, requests, responses
    client.close()


@pytest.mark.parametrize('host', ['127.0.0.1:8765', '[::1]', '169.254.169.254', '10.1.2.3',
    '192.168.1.2', '0.0.0.0', '224.0.0.1', '240.0.0.1', '[::ffff:127.0.0.1]', '[::ffff:10.0.0.1]'])
def test_url_rejects_nonpublic_addresses_before_http(photo_http, host):
    client, requests, _ = photo_http
    with pytest.raises(InventoryError, match='公网'):
        upload(client, url=f'http://{host}/photo.jpg')
    assert not requests


def test_dns_checks_all_answers(photo_http, monkeypatch):
    client, requests, _ = photo_http
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, '', ('::ffff:127.0.0.1', 443, 0, 0))])
    with pytest.raises(InventoryError, match='公网'):
        upload(client, url='https://photos.example.test/photo.jpg')
    assert not requests


def test_redirect_to_loopback_is_rejected(photo_http):
    client, requests, responses = photo_http
    responses.append(httpx.Response(302, headers={'Location': 'http://127.0.0.1:8765/photo.jpg'}))
    with pytest.raises(InventoryError, match='公网'):
        upload(client, url='https://photos.example.test/photo.jpg')
    assert len(requests) == 1


def test_public_redirects_pin_ip_and_preserve_tls_hostname(photo_http):
    client, requests, responses = photo_http
    responses.extend([httpx.Response(302, headers={'Location': '/next.jpg'}), httpx.Response(200, content=b'photo')])
    upload(client, url='https://photos.example.test/photo.jpg')
    assert len(requests) == 2
    for request in requests:
        assert request.url.host == '93.184.216.34'
        assert request.headers['host'] == 'photos.example.test'
        assert request.extensions['sni_hostname'] == 'photos.example.test'
        assert 'cookie' not in request.headers and 'origin' not in request.headers
    assert requests[-1].url.path == '/next.jpg'


def test_redirect_limit(photo_http):
    client, requests, responses = photo_http
    responses.extend(httpx.Response(302, headers={'Location': '/next.jpg'}) for _ in range(6))
    with pytest.raises(InventoryError, match='跳转'):
        upload(client, url='https://photos.example.test/photo.jpg')
    assert len(requests) == 6


@pytest.mark.parametrize('kind', ['stdin', 'fifo', 'directory'])
def test_local_special_files_never_open(photo_http, tmp_path, monkeypatch, kind):
    client, _, _ = photo_http
    path = tmp_path / kind
    if kind == 'stdin':
        path = Path('/dev/stdin')
    elif kind == 'fifo':
        os.mkfifo(path)
    else:
        path.mkdir()
    # Catch the old blocking path without ever reading stdin or opening a FIFO.
    original_open = Path.open
    def forbidden(file, *a, **kw):
        if file == path:
            raise AssertionError('special file must be rejected before opening')
        return original_open(file, *a, **kw)
    monkeypatch.setattr(Path, 'open', forbidden)
    with pytest.raises(InventoryError, match='普通文件'):
        upload(client, path=str(path))


def test_photo_directory_allowlist_checks_symlink_target(photo_http, tmp_path, monkeypatch):
    client, _, _ = photo_http
    allowed = tmp_path / 'allowed'
    allowed.mkdir()
    outside = tmp_path / 'outside.png'
    outside.write_bytes(b'photo')
    inside = allowed / 'inside.png'
    inside.write_bytes(b'photo')
    link = allowed / 'link.png'
    link.symlink_to(outside)
    monkeypatch.setenv('INVENTORY_PHOTO_DIRS', str(allowed))
    for path in (outside, link):
        with pytest.raises(InventoryError, match='允许目录'):
            upload(client, path=str(path))
    assert upload(client, path=str(inside)).endswith('.preview.jpg')
    monkeypatch.delenv('INVENTORY_PHOTO_DIRS')
    assert upload(client, path=str(outside)).endswith('.preview.jpg')


def test_mime_base64_whitespace(photo_http):
    client, _, _ = photo_http
    encoded = base64.encodebytes(b'photo' * 40).decode()
    assert upload(client, base64=' \t' + encoded + '\r\n').endswith('.preview.jpg')


def test_environment_port_and_implicit_warning(tmp_path, capsys):
    assert configuration(tmp_path, {})[0].endswith(':8765')
    assert '8765' in capsys.readouterr().err
    (tmp_path / '.inventory.env').write_text('INVENTORY_PORT=8877')
    assert configuration(tmp_path, {'INVENTORY_PORT': '8899'})[0].endswith(':8899')
    assert configuration(tmp_path, {'INVENTORY_PORT': '8899', 'INVENTORY_URL': 'http://localhost:8888'})[0].endswith(':8888')
    assert not capsys.readouterr().err


@pytest.mark.parametrize('url', ['http://example.com', 'http://10.1.2.3', 'http://192.168.1.2'])
def test_inventory_remote_requires_https(tmp_path, url):
    with pytest.raises(InventoryError, match='HTTPS'):
        configuration(tmp_path, {'INVENTORY_URL': url})


@pytest.mark.parametrize('url', ['http://localhost:8899', 'http://127.0.0.1:8899', 'http://[::1]:8899', 'https://example.com'])
def test_inventory_permitted_origins(tmp_path, url):
    assert configuration(tmp_path, {'INVENTORY_URL': url})[0] == url


@pytest.mark.parametrize('stage', ['dns', 'headers', 'body'])
def test_download_total_deadline(photo_http, monkeypatch, stage):
    client, _, _ = photo_http
    monkeypatch.setattr('inventory_mcp.PHOTO_DOWNLOAD_TIMEOUT', 0.05)
    if stage == 'dns':
        def stalled_dns(*a, **kw):
            time.sleep(0.3)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]
        monkeypatch.setattr(socket, 'getaddrinfo', stalled_dns)
    else:
        class Trickle(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(40):
                    await anyio.sleep(0.02)
                    yield b'x'
        async def handler(request):
            if stage == 'headers':
                await anyio.sleep(0.3)
            return httpx.Response(200, stream=Trickle())
        monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: ASYNC_HTTP_CLIENT(transport=httpx.MockTransport(handler), **kw))
    start = time.monotonic()
    with pytest.raises(InventoryError, match='总时限'):
        upload(client, url='https://photos.example.test/photo.jpg')
    assert time.monotonic() - start < 0.25


def test_redirect_rechecks_dns_even_for_same_host(photo_http, monkeypatch):
    client, requests, responses = photo_http
    addresses = iter(['93.184.216.34', '10.0.0.1'])
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', (next(addresses), 443))])
    responses.append(httpx.Response(302, headers={'Location': '/next.jpg'}))
    with pytest.raises(InventoryError, match='公网'):
        upload(client, url='https://photos.example.test/photo.jpg')
    assert len(requests) == 1


def test_regular_file_replaced_by_fifo_before_open(photo_http, tmp_path, monkeypatch):
    client, _, _ = photo_http
    path = tmp_path / 'photo.png'
    path.write_bytes(b'photo')
    original_open = os.open
    def replace_then_open(file, flags, *args, **kwargs):
        assert flags & os.O_NONBLOCK
        path.unlink()
        os.mkfifo(path)
        return original_open(file, flags, *args, **kwargs)
    monkeypatch.setattr(os, 'open', replace_then_open)
    with pytest.raises(InventoryError, match='普通文件'):
        upload(client, path=str(path))


def test_invalid_port_has_inventory_error(tmp_path):
    with pytest.raises(InventoryError, match='^INVENTORY_PORT 无效$'):
        configuration(tmp_path, {'INVENTORY_PORT': 'not-a-number'})


def test_photo_directories_anchor_to_checkout(photo_http, tmp_path, monkeypatch):
    client, _, _ = photo_http
    client.checkout = tmp_path
    allowed = tmp_path / 'photos'
    allowed.mkdir()
    inside = allowed / 'one.png'
    inside.write_bytes(b'photo')
    outside = tmp_path / 'outside.png'
    outside.write_bytes(b'photo')
    (tmp_path / '.inventory.env').write_text('INVENTORY_PHOTO_DIRS=photos\n')
    monkeypatch.chdir('/')
    assert upload(client, path=str(inside)).endswith('.preview.jpg')
    with pytest.raises(InventoryError, match='允许目录'):
        upload(client, path=str(outside))
    monkeypatch.setenv('INVENTORY_PHOTO_DIRS', '')
    with pytest.raises(InventoryError, match='允许目录'):
        upload(client, path=str(inside))


def test_download_tries_all_checked_addresses(photo_http, monkeypatch):
    client, _, _ = photo_http
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, '', ('2606:4700:4700::1111', 443, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))])
    tried = []
    def handler(request):
        tried.append(request.url.host)
        if ':' in request.url.host:
            raise httpx.ConnectError('No IPv6 route')
        return httpx.Response(200, content=b'photo')
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: ASYNC_HTTP_CLIENT(transport=httpx.MockTransport(handler), **kw))
    assert upload(client, url='https://photos.example.test/photo.jpg').endswith('.preview.jpg')
    assert tried == ['2606:4700:4700::1111', '93.184.216.34']


@pytest.mark.parametrize('tool', ['create_item', 'collect_photos'])
def test_photo_tool_has_one_deadline_for_all_photos(photo_http, monkeypatch, tool):
    client, requests, _ = photo_http
    monkeypatch.setattr('inventory_mcp.PHOTO_TOOL_TIMEOUT', 0.08)
    monkeypatch.setattr(client, 'receipt', lambda op: None)
    async def slow_download(url):
        await anyio.sleep(0.05)
        return b'photo'
    monkeypatch.setattr('inventory_mcp.download_photo', slow_download)
    submitted = []
    monkeypatch.setattr(client, 'submit', lambda *a: submitted.append(a))
    async def run():
        with pytest.raises(InventoryError, match='照片操作超过总时限'):
            await client.write_photos(tool, [PhotoSource(url=f'https://photos.test/{n}') for n in range(3)],
                                      {'location_id': 'test-location'}, '', '/api/agent/items')
    anyio.run(run)
    assert not submitted


def test_changed_file_during_photo_preparation_does_not_write(photo_http, tmp_path, monkeypatch):
    client, _, _ = photo_http
    path = tmp_path / 'capture.jpg'
    path.write_bytes(b'first')
    def receipt(op):
        path.write_bytes(b'changed')
        return None
    monkeypatch.setattr(client, 'receipt', receipt)
    submitted = []
    monkeypatch.setattr(client, 'submit', lambda *a: submitted.append(a))
    async def run():
        with pytest.raises(InventoryError, match='发生变化'):
            await client.write_photos('create_item', [PhotoSource(path=str(path))], {'location_id': 'test-location'}, '', '/api/agent/items')
    anyio.run(run)
    assert not submitted


@pytest.mark.parametrize('failure,code,retry', [
    ('dns', 'transport_unavailable', 'wait'),
    ('dns_again', 'transport_unavailable', 'wait'),
    ('dns_noname', 'transport_unavailable', 'wait'),
    (400, 'photo_download_rejected', 'never'),
    (404, 'photo_download_rejected', 'never'),
    (408, 'transport_unavailable', 'wait'),
    (429, 'transport_unavailable', 'wait'),
    (503, 'transport_unavailable', 'wait'),
])
def test_photo_download_errors_have_actionable_retry_hints(photo_http, monkeypatch, failure, code, retry):
    client, requests, responses = photo_http
    if isinstance(failure, str) and failure.startswith('dns'):
        def missing(*a, **kw):
            errno = {'dns_again': socket.EAI_AGAIN, 'dns_noname': socket.EAI_NONAME}.get(failure, 0)
            raise socket.gaierror(errno, 'PRIVATE url')
        monkeypatch.setattr(socket, 'getaddrinfo', missing)
    else:
        responses.append(httpx.Response(failure))
    with pytest.raises(InventoryError) as caught:
        upload(client, url='https://photos.example.test/photo.jpg')
    assert caught.value.payload['code'] == code
    assert caught.value.payload['retry'] == retry
    assert 'PRIVATE' not in str(caught.value.payload)
