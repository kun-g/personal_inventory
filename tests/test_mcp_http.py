"""Real Streamable HTTP clients against CLI processes and temporary inventory only."""
import base64
from contextlib import asynccontextmanager
import io
import json
import os
import socket
import subprocess
import sys
import threading

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image
import pytest
from werkzeug.serving import make_server

from app import create_app
from inventory_mcp import InventoryError, ROOT, create_server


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
async def http_server(inventory, host, tmp_path):
    family = socket.AF_INET6 if host == '::1' else socket.AF_INET
    with socket.socket(family) as reservation:
        try:
            reservation.bind((host, 0))
        except OSError:
            if host == '::1':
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
    with (tmp_path / 'mcp-http.log').open('w+') as log:
        process = subprocess.Popen(
            [sys.executable, str(ROOT / 'inventory_mcp.py'), '--transport', 'streamable-http',
             '--host', host, '--port', str(port)],
            cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=1) as http:
                with anyio.fail_after(15):
                    while True:
                        if process.poll() is not None:
                            log.seek(0)
                            pytest.fail(f'MCP exited before listening: {log.read()}')
                        try:
                            response = await http.get(endpoint)
                            assert response.status_code in (400, 406), response.text
                            break
                        except httpx.ConnectError:
                            await anyio.sleep(0.05)
                yield endpoint, http
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@asynccontextmanager
async def session_at(endpoint, http):
    async with streamable_http_client(endpoint, http_client=http) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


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
            async with session_at(endpoint, http) as session:
                catalog = {tool.name: tool for tool in (await session.list_tools()).tools}
                assert len(catalog) == 13
                assert catalog['search_items'].annotations.readOnlyHint
                assert catalog['update_item'].annotations.idempotentHint
                taxonomy = await session.read_resource('inventory://taxonomy')
                assert '开发板与模块' in taxonomy.contents[0].text
                location = await call(session, 'create_location', name='HTTP 测试盒', code='M2')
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

        # A new CLI process and HTTP session must reuse the backend's durable receipt.
        async with http_server(inventory, host, tmp_path) as (endpoint, http):
            async with session_at(endpoint, http) as session:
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
