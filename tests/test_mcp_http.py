"""Real Streamable HTTP clients against CLI processes and temporary inventory only."""
import base64
from contextlib import asynccontextmanager
import errno
import io
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image
import pytest
from werkzeug.serving import make_server

from app import create_app
from inventory_mcp import InventoryClient, InventoryError, ROOT, create_server, local_photo
from inventory_mcp_http import HTTPListenError, HTTP_MAX_BODY_BYTES, MCP_PORT, run_http, write_token


@pytest.fixture
def httpx_allowed_hosts():
    # This module owns temporary loopback HTTP servers; production 8765 remains blocked.
    return {'127.0.0.1', '::1'}


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    monkeypatch.setenv('INVENTORY_NO_AUTH', '0')
    app = create_app(tmp_path / 'data', testing=True)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', app.config['DATA_DIR']
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@asynccontextmanager
async def http_server(inventory, host, tmp_path, photo_dirs=None, port=None):
    family = socket.AF_INET6 if host == '::1' else socket.AF_INET
    with socket.socket(family) as reservation:
        reservation.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            reservation.bind((host, port or 0))
        except OSError:
            if host == '::1' and port is None:
                pytest.skip('IPv6 loopback is unavailable on this host')
            raise
        port = reservation.getsockname()[1]
    assert port != 8765
    authority = f'[{host}]:{port}' if host == '::1' else f'{host}:{port}'
    endpoint = f'http://{authority}/mcp'
    backend_url, data = inventory
    env = {**os.environ, 'INVENTORY_URL': backend_url, 'INVENTORY_DATA': str(data),
           # The explicit local settings must win over SDK environment settings.
           'FASTMCP_HOST': '0.0.0.0', 'FASTMCP_PORT': '8765',
           'FASTMCP_TRANSPORT_SECURITY__ENABLE_DNS_REBINDING_PROTECTION': 'false'}
    env.pop('INVENTORY_PHOTO_DIRS', None)
    if photo_dirs is not None:
        env['INVENTORY_PHOTO_DIRS'] = photo_dirs
    token_file = data / f'mcp-http-{host.replace(":", "_")}-{port}.token'
    with (tmp_path / 'mcp-http.log').open('w+') as log:
        process = subprocess.Popen(
            [sys.executable, str(ROOT / 'inventory_mcp.py'), '--transport', 'streamable-http',
             '--host', host, '--port', str(port), '--checkout', str(tmp_path)],
            cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=30) as http:
                with anyio.fail_after(15):
                    while True:
                        if process.poll() is not None:
                            log.seek(0)
                            pytest.fail(f'MCP exited before listening: {log.read()}')
                        try:
                            response = await http.get(endpoint)
                            assert response.status_code == 401, response.text
                            break
                        except httpx.ConnectError:
                            await anyio.sleep(0.05)
                assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
                token = token_file.read_text().strip()
                assert len(token) >= 43
                http.headers['Authorization'] = f'Bearer {token}'
                yield endpoint, http
                log.flush()
                log.seek(0)
                assert token not in log.read()
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            assert not token_file.exists(), 'Graceful SIGTERM shutdown must remove its token'


@asynccontextmanager
async def session_at(endpoint, http):
    # The SDK owns the session client; keep probes and negative cases separate.
    async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(30, read=60),
                                headers={'Authorization': http.headers['Authorization']}) as session_http:
        async with streamable_http_client(endpoint, http_client=session_http) as (read, write, get_id):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session, get_id


async def call(session, tool_name, **arguments):
    response = await session.call_tool(tool_name, arguments)
    assert not response.isError, response.content
    return json.loads(response.content[0].text)


@pytest.mark.parametrize('host', ['127.0.0.1', '::1'])
def test_streamable_http_end_to_end(inventory, tmp_path, host):
    photo = io.BytesIO()
    Image.new('RGB', (20, 20), 'green').save(photo, format='PNG')

    async def workflow():
        async with http_server(inventory, host, tmp_path) as (endpoint, http):
            # Reject DNS rebinding and cross-origin web requests before any tool runs.
            assert (await http.get(endpoint, headers={'Host': 'inventory.example:1234'})).status_code == 421
            assert (await http.get(endpoint, headers={'Origin': 'https://example.com'})).status_code == 403
            # Even a loopback-prefix spoof must fail (no wildcard port matching).
            assert (await http.get(endpoint, headers={'Origin': 'http://127.0.0.1:80.evil.test'})).status_code == 403
            async with session_at(endpoint, http) as (session, get_id):
                catalog = {tool.name: tool for tool in (await session.list_tools()).tools}
                assert len(catalog) == 39
                assert catalog['search_items'].annotations.readOnlyHint
                assert catalog['update_item'].annotations.idempotentHint
                assert '32 MiB' in catalog['create_item'].description
                assert 'path 默认禁用' in catalog['collect_photos'].description
                taxonomy = await session.read_resource('inventory://taxonomy')
                assert '开发板与模块' in taxonomy.contents[0].text
                restock = await call(session, 'list_consumables')
                assert restock['horizon_days'] == 30 and 'summary' in restock and 'items' in restock
                location = await call(session, 'create_location', name='HTTP 测试盒', code='M2')
                invalid_write = {'jsonrpc': '2.0', 'id': 90, 'method': 'tools/call',
                    'params': {'name': 'create_location', 'arguments': {'name': '不应写入', 'code': 'DENIED'}}}
                headers = {'Mcp-Session-Id': get_id(), 'Accept': 'application/json, text/event-stream'}
                for extra, status in [({'Host': 'evil.example'}, 421),
                        ({'Origin': 'https://example.com'}, 403),
                        ({'Origin': 'http://127.0.0.1:80.evil.test'}, 403),
                        ({'Authorization': ''}, 401), ({'Authorization': 'Bearer wrong'}, 401)]:
                    denied = await http.post(endpoint, headers={**headers, **extra}, json=invalid_write)
                    assert denied.status_code == status, denied.text
                async with httpx.AsyncClient(trust_env=False) as unauthenticated:
                    for method in ('GET', 'POST', 'DELETE'):
                        rejected = await unauthenticated.request(method, endpoint)
                        assert rejected.status_code == 401
                        assert rejected.json() == {'error': '需要有效的 MCP bearer token',
                            'code': 'auth_required', 'retry': 'never', 'details': {}}
                        assert rejected.headers['WWW-Authenticate'] == 'Bearer'
                locations = await session.call_tool('list_locations', {})
                assert len(locations.content) == 3  # Rejected POSTs did not write.
                temporary = await call(session, 'create_location', name='HTTP 空位置', code='EMPTY')
                loc_id = temporary['result']['id']
                for tool_name, fields in [('update_location', {'changes': {'name': '拒绝修改'}}),
                                         ('archive_location', {}), ('delete_location', {})]:
                    invalid_write['params'] = {'name': tool_name, 'arguments': {
                        'location_id': loc_id, 'reason': '未授权请求', **fields}}
                    denied = await http.post(endpoint, headers={**headers, 'Authorization': ''}, json=invalid_write)
                    assert denied.status_code == 401
                edited_location = await call(session, 'update_location', location_id=loc_id,
                                             changes={'name': 'HTTP 改名'}, reason='测试编辑', request_key='edit-1')
                archived_location = await call(session, 'archive_location', location_id=loc_id, reason='测试归档', request_key='archive-1')
                assert archived_location['result']['archived'] == 1
                deleted_location = await call(session, 'delete_location', location_id=loc_id, reason='测试删除', request_key='delete-1')
                restored_location = await call(session, 'revert_change', **deleted_location['undo']['arguments'], reason='测试恢复', request_key='undo-delete-1')
                assert restored_location['result']['id'] == loc_id
                assert restored_location['result']['name'] == edited_location['result']['name']
                created = await call(session, 'create_item',
                    photos=[{'base64': base64.b64encode(photo.getvalue()).decode()}],
                    location_id=location['result']['id'], reason='HTTP 测试入库')
                item_id = created['result']['id']
                found = await call(session, 'search_items', location='HTTP 测试盒')
                assert found['id'] == item_id
                arguments = dict(item_id=item_id, changes={'category': '工具'}, reason='HTTP 核对分类')
                updated = await call(session, 'update_item', **arguments)
                assert updated['replayed'] is False
                assert updated['result']['version'] == 2
                assert await call(session, 'update_item', **arguments) == {**updated, 'replayed': True}
            old_credential = http.headers['Authorization']
            old_port = httpx.URL(endpoint).port

        # A new CLI process and HTTP session must reuse the backend's durable receipt.
        async with http_server(inventory, host, tmp_path, port=old_port) as (endpoint, http):
            assert http.headers['Authorization'] != old_credential
            assert (await http.get(endpoint, headers={'Authorization': old_credential})).status_code == 401
            async with session_at(endpoint, http) as (session, _):
                assert await call(session, 'update_item', **arguments) == {**updated, 'replayed': True}
                details = await call(session, 'get_item', item_id=item_id)
                assert details['item']['category'] == '工具'
                assert details['item']['version'] == 2
                assert len(details['history']) == 2
                assert all(entry['reason'].startswith('[agent] ') for entry in details['history'])

    anyio.run(workflow)


@pytest.mark.parametrize('host', ['0.0.0.0', '::', '192.168.1.2', 'example.com',
                                   'localhost', '127.0.0.2', '::ffff:127.0.0.1'])
def test_reject_non_loopback_bind_before_startup(tmp_path, host):
    with pytest.raises(InventoryError, match='只允许监听'):
        create_server(None, host=host)
    # An invalid backend configuration proves rejection precedes backend setup too.
    result = subprocess.run(
        [sys.executable, str(ROOT / 'inventory_mcp.py'), '--transport', 'streamable-http', '--host', host],
        cwd=tmp_path, env={**os.environ, 'INVENTORY_URL': 'file:///invalid'},
        capture_output=True, text=True, timeout=10)
    assert result.returncode == 2
    assert '--host: invalid choice' in result.stderr
    assert 'Traceback' not in result.stderr


@pytest.mark.parametrize('port', [0, -1, 65536])
def test_reject_invalid_listen_port(port):
    with pytest.raises(InventoryError, match='监听端口'):
        create_server(None, port=port)


@pytest.mark.parametrize('backend_url,port', [
    ('http://127.0.0.1:8877', 8765), ('http://127.0.0.1:8877', 8877),
    ('http://[::1]:8877', 8877), ('http://localhost', 80), ('https://example.com', 443)])
def test_reject_reserved_and_backend_port_before_startup(tmp_path, backend_url, port):
    assert MCP_PORT < 8765  # worktree_setup allocates upwards from 8766.
    result = subprocess.run(
        [sys.executable, str(ROOT / 'inventory_mcp.py'), '--transport', 'streamable-http', '--port', str(port)],
        cwd=tmp_path, env={**os.environ, 'INVENTORY_URL': backend_url, 'INVENTORY_DATA': str(tmp_path)},
        capture_output=True, text=True, timeout=10)
    assert result.returncode == 2
    assert '不能与库存后端端口相同' in result.stderr
    assert not list(tmp_path.glob('*.token'))


def test_token_replaces_symlink_and_insecure_file_without_exposing_secret(tmp_path):
    outside = tmp_path / 'outside'
    outside.write_text('untouched')
    target = tmp_path / 'mcp-http-127.0.0.1-8760.token'
    target.symlink_to(outside)
    first, path = write_token(tmp_path, '127.0.0.1', 8760)
    assert path == target and not path.is_symlink()
    assert outside.read_text() == 'untouched'
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.chmod(0o644)
    second, _ = write_token(tmp_path, '127.0.0.1', 8760)
    assert second != first and path.read_text().strip() == second
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_duplicate_start_preserves_running_servers_token(tmp_path, monkeypatch):
    listener = MagicMock()
    listener.__enter__.return_value = listener
    listener.bind.side_effect = OSError(errno.EADDRINUSE, 'Address already in use')
    monkeypatch.setattr('inventory_mcp_http.socket.socket', lambda *args: listener)
    token, path = write_token(tmp_path, '127.0.0.1', MCP_PORT)
    server = SimpleNamespace(settings=SimpleNamespace(host='127.0.0.1', port=MCP_PORT))
    with pytest.raises(HTTPListenError, match='端口已被占用'):
        run_http(server, tmp_path)
    assert path.read_text().strip() == token


@pytest.mark.parametrize('setting', [None, '', ':'])
def test_http_path_requires_allowlist_before_reading(tmp_path, monkeypatch, setting):
    if setting is None:
        monkeypatch.delenv('INVENTORY_PHOTO_DIRS', raising=False)
    else:
        monkeypatch.setenv('INVENTORY_PHOTO_DIRS', setting)
    path = tmp_path / 'private.txt'
    path.write_bytes(b'private')
    def forbidden(*args, **kwargs):
        pytest.fail('HTTP path without allowlist must not resolve or open the input path')
    monkeypatch.setattr(os, 'open', forbidden)
    original_resolve = type(path).resolve
    def guarded_resolve(candidate, *args, **kwargs):
        if candidate == path:
            forbidden()
        return original_resolve(candidate, *args, **kwargs)
    monkeypatch.setattr(type(path), 'resolve', guarded_resolve)
    with pytest.raises(InventoryError, match='禁用|允许目录'):
        local_photo(str(path), tmp_path, require_allowlist=True)


@pytest.mark.parametrize('expired', [False, True])
def test_sync_tools_run_in_threads_and_share_login(tmp_path, expired):
    (tmp_path / 'access-code.txt').write_text('test-only-password')
    counters = {'session': 0, 'login': 0, 'locations': 0}
    lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()
    main_thread = threading.get_ident()

    def handler(request):
        assert threading.get_ident() != main_thread
        key = request.url.path.rsplit('/', 1)[-1]
        with lock:
            counters[key] += 1
            count = counters[key]
        if key == 'session':
            # Give the other tool a chance to contend for the same login.
            time.sleep(0.03)
            return httpx.Response(200, json={'authenticated': False})
        if key == 'login':
            return httpx.Response(200, json={})
        if count == 1:
            entered.set()
            assert release.wait(3), 'Tool execution blocked the async event loop'
            if expired:
                return httpx.Response(401, json={'error': 'expired'})
        return httpx.Response(200, json=[])

    client = InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(handler))
    if expired:
        client.authenticated = True
    async def workflow():
        server = create_server(client)
        async with anyio.create_task_group() as group:
            group.start_soon(server.call_tool, 'list_locations', {})
            group.start_soon(server.call_tool, 'list_locations', {})
            assert await anyio.to_thread.run_sync(entered.wait, 2)
            release.set()
    try:
        anyio.run(workflow)
        assert counters['session'] == counters['login'] == 1
        assert counters['locations'] == (3 if expired else 2)
    finally:
        release.set()
        client.close()


def test_http_photo_policy_and_request_body_limit(inventory, tmp_path):
    path = tmp_path / 'synthetic.png'
    image = io.BytesIO()
    Image.new('RGB', (20, 20), 'blue').save(image, format='PNG')
    path.write_bytes(image.getvalue())

    async def workflow():
        async with http_server(inventory, '127.0.0.1', tmp_path) as (endpoint, http):
            async with session_at(endpoint, http) as (session, get_id):
                location = await call(session, 'create_location', name='照片测试', code='PHOTO')
                arguments = {'photos': [{'path': str(path)}], 'location_id': location['result']['id'], 'reason': '测试'}
                for tool in ('create_item', 'collect_photos'):
                    args = arguments if tool == 'create_item' else {k: v for k, v in arguments.items() if k != 'reason'}
                    denied = await session.call_tool(tool, args)
                    assert denied.isError and 'path 默认禁用' in denied.content[0].text
                # A single photo just over the SDK's old 4 MiB JSON cap now succeeds.
                arguments['photos'] = [{'base64': base64.b64encode(image.getvalue() + b'\0' * (4 * 1024 * 1024)).decode()}]
                created = await call(session, 'create_item', **arguments)
                assert created['result']['version'] == 1
                headers = {'Mcp-Session-Id': get_id(), 'Accept': 'application/json, text/event-stream'}
                body = json.dumps({'jsonrpc': '2.0', 'id': 100, 'method': 'tools/call',
                    'params': {'name': 'create_location', 'arguments': {'name': '不能保存', 'code': 'LARGE'}}}).encode()
                oversized = body + b' ' * (HTTP_MAX_BODY_BYTES + 1 - len(body))
                for chunked in (False, True):
                    async def chunks():
                        for start in range(0, len(oversized), 1024 * 1024):
                            yield oversized[start:start + 1024 * 1024]
                    response = await http.post(endpoint, headers={**headers, 'Content-Type': 'application/json'},
                                               content=chunks() if chunked else oversized)
                    assert response.status_code == 413
                    assert '32 MiB' in response.json()['error'] and '分批' in response.json()['error']
                    assert response.json()['code'] == 'payload_too_large'
                    assert response.json()['retry'] == 'never' and response.json()['details'] == {}
                assert len((await session.call_tool('list_locations', {})).content) == 3
                assert len((await session.call_tool('search_items', {})).content) == 1

        # The explicit allowlist enables only paths whose resolved target is inside it.
        allowed = tmp_path / 'allowed'
        allowed.mkdir()
        inside = allowed / 'inside.png'
        inside.write_bytes(image.getvalue())
        link = allowed / 'escape.png'
        link.symlink_to(path)
        async with http_server(inventory, '127.0.0.1', tmp_path, str(allowed)) as (endpoint, http):
            async with session_at(endpoint, http) as (session, _):
                for source in (path, link):
                    arguments['photos'] = [{'path': str(source)}]
                    denied = await session.call_tool('create_item', arguments)
                    assert denied.isError and '允许目录' in denied.content[0].text
                arguments['photos'] = [{'path': str(inside)}]
                assert (await call(session, 'create_item', **arguments))['result']['version'] == 1

    anyio.run(workflow)


@pytest.mark.parametrize('source_kind', ['path', 'photo_id'])
@pytest.mark.parametrize('receipt_exists', [False, True])
def test_showcase_http_sources_rejected_before_file_read_or_receipt(tmp_path, monkeypatch, source_kind, receipt_exists):
    from mcp.server.fastmcp.exceptions import ToolError
    from unittest.mock import Mock
    monkeypatch.delenv('INVENTORY_PHOTO_DIRS', raising=False)
    path = tmp_path / 'candidate.png'
    image = io.BytesIO()
    Image.new('RGB', (20, 20), 'blue').save(image, 'PNG')
    path.write_bytes(image.getvalue())
    client = InventoryClient('http://inventory.test', tmp_path, checkout=tmp_path, http_mode=True)
    receipt = Mock(return_value={'replayed': True, 'result': {}} if receipt_exists else None)
    monkeypatch.setattr(client, 'receipt', receipt)
    real_open = os.open
    reads = []
    def checked_open(file, *args, **kwargs):
        if os.fspath(file) == str(path):
            reads.append(file)
        return real_open(file, *args, **kwargs)
    monkeypatch.setattr(os, 'open', checked_open)
    source = {'path': str(path)} if source_kind == 'path' else {'photo_id': 'a' * 64 + '.preview.jpg'}
    async def workflow():
        server = create_server(client)
        with pytest.raises(ToolError, match='path 默认禁用|不接受 photo_id'):
            await server.call_tool('submit_showcase_candidate', {
                'item_id': '12345678-1234-4234-9234-123456789abc', 'kind': 'reference', 'photo': source,
                'source_url': 'https://brand.example/product', 'image_url': 'https://brand.example/photo.png',
                'source': '品牌', 'official_source': True, 'reason': '官方候选'})
    try:
        anyio.run(workflow)
        assert reads == []
        receipt.assert_not_called()
    finally:
        client.close()


@pytest.mark.parametrize('tool_name', ['get_showcase_candidates', 'get_showcase_image', 'set_item_showcase', 'request_item_cutout'])
def test_showcase_sync_tools_do_not_block_http_event_loop(tmp_path, tool_name):
    main_thread = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    photo = io.BytesIO()
    Image.new('RGB', (20, 20), 'red').save(photo, 'JPEG')
    item_id = '12345678-1234-4234-9234-123456789abc'
    photo_id = 'a' * 64 + '.preview.jpg'
    def handler(request):
        assert threading.get_ident() != main_thread
        entered.set()
        assert release.wait(3), 'Showcase tool blocked the HTTP event loop'
        if request.url.path == '/api/session':
            return httpx.Response(200, json={'authenticated': True, 'no_auth': True})
        if '/operations/' in request.url.path:
            return httpx.Response(404)
        if request.url.path.startswith('/photos/'):
            return httpx.Response(200, content=photo.getvalue(), headers={'Content-Type': 'image/jpeg'})
        if request.method == 'GET':
            return httpx.Response(200, json={'current': {'kind': 'generated', 'resolved_kind': 'generated',
                'label': 'AI 生成', 'url': '/photos/' + photo_id, 'source_url': None}, 'candidates': []})
        return httpx.Response(200, json={'kind': 'original', 'version': 2})
    client = InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(handler), http_mode=True)
    args = {'item_id': item_id}
    if tool_name == 'set_item_showcase':
        args.update(kind='original', version=1, reason='用户明确选择', confirmed_by_user=True, photo_id=photo_id)
    elif tool_name == 'request_item_cutout':
        args['photo_id'] = photo_id
    results = []
    async def workflow():
        server = create_server(client)
        async def invoke():
            results.append(await server.call_tool(tool_name, args))
        async with anyio.create_task_group() as group:
            group.start_soon(invoke)
            with anyio.fail_after(2):
                while not entered.is_set():
                    await anyio.sleep(0.005)
            release.set()
    try:
        anyio.run(workflow)
        assert len(results) == 1
        if tool_name == 'get_showcase_image':
            assert results[0].structuredContent['label'] == 'AI 生成'
            assert results[0].content[1].mimeType == 'image/jpeg'
    finally:
        release.set()
        client.close()
