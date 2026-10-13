"""Issue #49 regressions with fake sockets/backends and temporary files only."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import errno
import hashlib
import multiprocessing
from pathlib import Path
import socket
import stat
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import anyio
import httpx
import pytest
from starlette.applications import Starlette

import inventory_mcp as adapter
import inventory_mcp_http as transport


@pytest.fixture
def startup(tmp_path, monkeypatch):
    listener = MagicMock()
    listener.__enter__.return_value = listener
    monkeypatch.setattr(transport.socket, 'socket', Mock(return_value=listener))
    server = Mock()
    monkeypatch.setattr(transport.uvicorn, 'Server', Mock(return_value=server))
    app = Starlette()
    mcp = SimpleNamespace(settings=SimpleNamespace(host='127.0.0.1', port=transport.MCP_PORT),
                          streamable_http_app=Mock(return_value=app))
    path = tmp_path / f'mcp-http-127.0.0.1-{transport.MCP_PORT}.token'
    return mcp, listener, server, path, app


@pytest.mark.parametrize('failure', [None, 'app', 'config', 'run', 'interrupt'])
def test_token_cleanup_on_shutdown_or_startup_error(startup, tmp_path, monkeypatch, failure):
    mcp, _, server, path, _ = startup
    if failure == 'app':
        mcp.streamable_http_app.side_effect = RuntimeError('app failed')
    elif failure == 'config':
        monkeypatch.setattr(transport.uvicorn, 'Config', Mock(side_effect=RuntimeError('config failed')))
    elif failure:
        server.run.side_effect = KeyboardInterrupt if failure == 'interrupt' else RuntimeError('run failed')
    else:
        server.run.side_effect = lambda **kwargs: path.read_text()
    if failure:
        with pytest.raises(KeyboardInterrupt if failure == 'interrupt' else RuntimeError):
            transport.run_http(mcp, tmp_path)
    else:
        transport.run_http(mcp, tmp_path)
    assert not path.exists()


@pytest.mark.parametrize('replacement', ['new-token', 'symlink', 'removed'])
def test_shutdown_preserves_replacement_token(startup, tmp_path, replacement):
    mcp, _, server, path, _ = startup
    other = tmp_path / 'other'
    other.write_text('other credential')

    def replace(**kwargs):
        if replacement == 'new-token':
            transport.write_token(tmp_path, mcp.settings.host, mcp.settings.port)
        else:
            path.unlink()
            if replacement == 'symlink':
                path.symlink_to(other)
    server.run.side_effect = replace
    transport.run_http(mcp, tmp_path)
    assert path.exists() == (replacement != 'removed')
    assert other.read_text() == 'other credential'
    if replacement == 'symlink':
        assert path.is_symlink()


def _paused_token_cleanup(path, token, checked, resume):
    original_unlink = Path.unlink

    def unlink(candidate, *args, **kwargs):
        if candidate == path:
            checked.set()  # Ownership matched; stop immediately before deletion.
            assert resume.wait(10), 'parent did not release cleanup'
        return original_unlink(candidate, *args, **kwargs)

    with patch.object(Path, 'unlink', unlink):
        transport.remove_token(path, token)


def _contending_token_writer(data_dir, result):
    original_flock = transport.fcntl.flock

    def flock(file, operation):
        if operation == transport.fcntl.LOCK_EX:
            # Report actual lock contention, rather than infer it from a sleep.
            try:
                original_flock(file, operation | transport.fcntl.LOCK_NB)
            except BlockingIOError:
                result.put('blocked')
            else:
                result.put('acquired-before-cleanup')
                return
        original_flock(file, operation)

    with patch.object(transport.fcntl, 'flock', flock):
        token, _ = transport.write_token(data_dir, '127.0.0.1', transport.MCP_PORT)
        result.put(token)


def test_token_publication_waits_for_ownership_check_and_deletion(tmp_path):
    token, path = transport.write_token(tmp_path, '127.0.0.1', transport.MCP_PORT)
    ctx = multiprocessing.get_context('spawn')
    checked, resume, result = ctx.Event(), ctx.Event(), ctx.Queue()
    cleaner = ctx.Process(target=_paused_token_cleanup, args=(path, token, checked, resume))
    writer = ctx.Process(target=_contending_token_writer, args=(tmp_path, result))
    processes = []
    try:
        cleaner.start()
        processes.append(cleaner)
        assert checked.wait(10)
        writer.start()
        processes.append(writer)
        assert result.get(timeout=10) == 'blocked'
        assert path.read_text().strip() == token
        resume.set()
        new_token = result.get(timeout=10)
        for process in processes:
            process.join(10)
            assert process.exitcode == 0
        assert new_token != token
        assert path.read_text().strip() == new_token
        # A repeated shutdown callback must preserve the newly published token too.
        transport.remove_token(path, token)
        assert path.read_text().strip() == new_token
        transport.remove_token(path, new_token)
        assert not path.exists()
        lock_path = path.with_suffix('.lock')
        assert lock_path.read_bytes() == b''
        assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600
    finally:
        resume.set()
        for process in processes:
            process.join(5)
            if process.is_alive():
                process.terminate()
                process.join(5)
        result.close()


def test_lifespan_cleans_token_before_uvicorn_returns(startup, tmp_path, monkeypatch):
    mcp, _, server, path, app = startup
    events = []

    @asynccontextmanager
    async def sdk_lifespan(app):
        events.append('start')
        yield {'sdk_state': 'preserved'}
        events.append('stop')
    app.router.lifespan_context = sdk_lifespan

    def serve(**kwargs):
        # anyio's event loop needs real sockets; only the listener must be mocked.
        monkeypatch.undo()
        async def lifetime():
            async with app.router.lifespan_context(app) as state:
                assert state == {'sdk_state': 'preserved'}
                assert path.exists()
            assert not path.exists()  # Uvicorn may re-raise SIGTERM at this point.
        anyio.run(lifetime)
    server.run.side_effect = serve
    transport.run_http(mcp, tmp_path)
    assert events == ['start', 'stop']


@pytest.mark.parametrize('platform', ['darwin', 'linux'])
@pytest.mark.parametrize('host', ['127.0.0.1', '::1'])
def test_listener_reuse_is_disabled_on_macos(startup, tmp_path, monkeypatch, platform, host):
    mcp, listener, _, _, _ = startup
    mcp.settings.host = host
    monkeypatch.setattr(transport.sys, 'platform', platform)
    transport.run_http(mcp, tmp_path)
    options = [call.args for call in listener.setsockopt.call_args_list]
    assert ((socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) in options) == (platform != 'darwin')
    assert ((socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1) in options) == (host == '::1')
    listener.bind.assert_called_once_with((host, transport.MCP_PORT))


@pytest.mark.parametrize('host,port', [('0.0.0.0', 8760), ('localhost', 8760),
                                       ('127.0.0.1', 0), ('127.0.0.1', -1), ('::1', 65536),
                                       ('127.0.0.1', True), ('::1', False)])
def test_both_server_entrypoints_reject_invalid_listener_before_socket(tmp_path, monkeypatch, host, port):
    open_socket = Mock(side_effect=AssertionError('must validate before opening socket'))
    monkeypatch.setattr(transport.socket, 'socket', open_socket)
    client = SimpleNamespace(http_mode=True, url='http://127.0.0.1:8877')
    with pytest.raises(adapter.InventoryError, match='监听') as created:
        adapter.create_server(client, host=host, port=port)
    mcp = SimpleNamespace(settings=SimpleNamespace(host=host, port=port))
    with pytest.raises(ValueError, match='监听') as started:
        transport.run_http(mcp, tmp_path)
    assert str(created.value) == str(started.value)
    open_socket.assert_not_called()
    assert not list(tmp_path.glob('*.token'))


@pytest.mark.parametrize('failure', [errno.EADDRINUSE, errno.EACCES])
def test_cli_bind_failure_is_friendly_and_preserves_existing_token(startup, tmp_path, monkeypatch, capsys, failure):
    _, listener, server, path, _ = startup
    token, _ = transport.write_token(tmp_path, '127.0.0.1', transport.MCP_PORT)
    listener.bind.side_effect = OSError(failure, 'mock bind failure')
    monkeypatch.setenv('INVENTORY_URL', 'http://127.0.0.1:8877')
    monkeypatch.setenv('INVENTORY_DATA', str(tmp_path))
    monkeypatch.setattr('sys.argv', ['inventory_mcp.py', '--transport', 'streamable-http'])
    with pytest.raises(SystemExit) as error:
        adapter.main()
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert 'MCP HTTP 无法监听 127.0.0.1:8760' in message
    assert ('端口已被占用' if failure == errno.EADDRINUSE else '请检查地址和端口') in message
    assert 'Traceback' not in message and token not in message
    assert path.read_text().strip() == token
    server.run.assert_not_called()


@pytest.mark.parametrize('url', ['http://localhost:bad', 'http://localhost:65536',
                                'http://localhost:0', 'http://[::1', 'file:///tmp/backend', '', None])
def test_invalid_backend_url_has_actionable_error(url):
    with pytest.raises(ValueError, match='库存后端 URL 无效'):
        transport.validate_http_port(8760, url)


@pytest.mark.parametrize('url', ['http://localhost:bad', 'http://localhost:65536', 'http://[::1'])
def test_cli_invalid_backend_reports_usage_without_traceback(tmp_path, monkeypatch, capsys, url):
    monkeypatch.setenv('INVENTORY_URL', url)
    monkeypatch.setenv('INVENTORY_DATA', str(tmp_path))
    monkeypatch.setattr('sys.argv', ['inventory_mcp.py', '--transport', 'streamable-http'])
    with pytest.raises(SystemExit) as error:
        adapter.main()
    assert error.value.code == 2
    output = capsys.readouterr().err
    assert 'error:' in output and 'Traceback' not in output
    assert not list(tmp_path.glob('*.token'))


def test_create_server_requires_client():
    with pytest.raises(adapter.InventoryError, match='需要 InventoryClient'):
        adapter.create_server(None)


@pytest.mark.parametrize('entry', ['guard', 'prepare', 'upload'])
def test_http_photo_id_rejection_shared_by_all_entrypoints(tmp_path, entry):
    source = adapter.PhotoSource(photo_id='a' * 64 + '.preview.jpg')
    http = Mock(side_effect=AssertionError('photo_id must fail before backend access'))
    client = adapter.InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(http), http_mode=True)
    try:
        with pytest.raises(adapter.InventoryError, match='HTTP 照片来源不接受 photo_id'):
            if entry == 'guard':
                adapter._guard_photo_sources({'nested': [source]}, tmp_path, True)
            elif entry == 'prepare':
                adapter.prepare_photos([source], tmp_path, True)
            else:
                anyio.run(client.upload, source)
        http.assert_not_called()
    finally:
        client.close()


@pytest.mark.parametrize('tool', ['create_item', 'collect_photos', 'submit_showcase_candidate', 'upload'])
@pytest.mark.parametrize('replay', [False, True])
def test_base64_decoded_once_in_worker_and_preserves_fingerprint(tmp_path, monkeypatch, tool, replay):
    main_thread = threading.get_ident()
    location_id = '23456789-1234-4234-9234-123456789abc'
    raw = b'synthetic-photo'
    encoded = base64.b64encode(raw).decode()
    calls, requests, fingerprints = [], [], []
    entered, release = threading.Event(), threading.Event()
    real_decode = adapter.decode_photo
    real_sha256 = hashlib.sha256

    def sha256(value=b'', *args, **kwargs):
        if value == raw:
            assert threading.get_ident() != main_thread, 'photo digest blocked the event loop'
        return real_sha256(value, *args, **kwargs)
    monkeypatch.setattr(adapter.hashlib, 'sha256', sha256)

    def decode(value):
        assert threading.get_ident() != main_thread
        calls.append(value)
        entered.set()
        assert release.wait(3), 'base64 decode blocked the event loop'
        return real_decode(value)
    monkeypatch.setattr(adapter, 'decode_photo', decode)

    def handler(request):
        requests.append(request)
        if request.url.path == '/api/session':
            return httpx.Response(200, json={'authenticated': True})
        if '/operations/' in request.url.path:
            return httpx.Response(200, json={'result': {'id': 'replayed'}}) if replay else httpx.Response(404)
        if request.url.path == '/api/locations':
            return httpx.Response(200, json=[{'id': location_id}])
        if request.url.path in ('/api/photos', '/api/showcase/photos/generated'):
            assert raw in request.read()
            return httpx.Response(200, json={'id': 'a' * 64 + '.preview.jpg'})
        return httpx.Response(200, json={'id': 'created'})

    client = adapter.InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(handler), http_mode=True)
    original_operation_id = client.operation_id
    def operation_id(name, arguments, key):
        fingerprints.append(arguments.get('photos', [arguments.get('photo')]))
        return original_operation_id(name, arguments, key)
    monkeypatch.setattr(client, 'operation_id', operation_id)

    async def workflow():
        server = adapter.create_server(client)
        async def invoke():
            if tool == 'upload':
                await client.upload(adapter.PhotoSource(base64=encoded))
            else:
                args = {'photos': [{'base64': encoded}], 'location_id': location_id}
                if tool == 'create_item':
                    args['reason'] = '测试'
                elif tool == 'submit_showcase_candidate':
                    args = {'photo': {'base64': encoded}, 'kind': 'generated', 'reason': '测试',
                            'item_id': '12345678-1234-4234-9234-123456789abc',
                            'generation_requested_by_user': True}
                await server.call_tool(tool, args)
        async with anyio.create_task_group() as group:
            group.start_soon(invoke)
            with anyio.fail_after(2):
                while not entered.is_set():
                    await anyio.sleep(0.005)
            release.set()
    try:
        anyio.run(workflow)
        assert calls == [encoded]
        if tool != 'upload':
            assert fingerprints == [[{'sha256': real_sha256(raw).hexdigest()}]]
        writes = [request for request in requests if request.method == 'POST']
        assert len(writes) == (1 if tool == 'upload' else 0 if replay else 2)
    finally:
        release.set()
        client.close()


@pytest.mark.parametrize('second_action', ['request', '_request', 'login', 'close'])
def test_shared_client_serializes_requests_auth_and_close(tmp_path, second_action):
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
    calls = []
    blocking_thread = None
    lock = threading.RLock()

    class ObservedLock:
        def __enter__(self):
            self.acquire()

        def acquire(self, **kwargs):
            if blocking_thread is not None and threading.get_ident() != blocking_thread:
                waiting.set()
            return lock.acquire(**kwargs)

        def release(self):
            lock.release()

        def __exit__(self, *args):
            self.release()

    def handler(request):
        nonlocal blocking_thread
        calls.append(request.url.path)
        if request.url.path == '/blocking':
            blocking_thread = threading.get_ident()
            entered.set()
            assert release.wait(3)
        return httpx.Response(200, json={'authenticated': True})

    client = adapter.InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(handler))
    client.http_lock = ObservedLock()
    client.authenticated = True
    def second():
        if second_action == 'login':
            client.login(expired_generation=client.auth_generation)
        elif second_action == 'close':
            client.close()
        else:
            getattr(client, second_action)('GET', '/second')
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.request, 'GET', '/blocking')
            assert entered.wait(2)
            following = pool.submit(second)
            try:
                assert waiting.wait(2), 'every shared client access must take the same lock'
                assert calls == ['/blocking']
                assert not client.http.is_closed
            finally:
                release.set()
            first.result(timeout=3)
            following.result(timeout=3)
        assert calls == ['/blocking'] + ([] if second_action == 'close' else
                                        ['/api/session'] if second_action == 'login' else ['/second'])
    finally:
        release.set()
        client.close()


def test_close_times_out_while_abandoned_request_holds_lock(tmp_path, capsys):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    def handler(request):
        entered.set()
        assert release.wait(5), 'test did not release abandoned worker'
        finished.set()
        return httpx.Response(200, json={})

    client = adapter.InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(handler))
    client.authenticated = True

    async def workflow():
        with pytest.raises(TimeoutError):
            with anyio.fail_after(0.1):
                await anyio.to_thread.run_sync(lambda: client.request('GET', '/slow'), abandon_on_cancel=True)
        assert entered.is_set() and not finished.is_set()
        before = time.monotonic()
        assert client.close(timeout=0.02) is False
        assert time.monotonic() - before < 0.5
        assert not client.http.is_closed
        release.set()
        assert await anyio.to_thread.run_sync(finished.wait, 2)
        assert client.close() is True
        assert client.http.is_closed

    try:
        anyio.run(workflow)
        assert '关闭等待超时' in capsys.readouterr().err
    finally:
        release.set()
        client.close()
