"""Issue #67: compatibility, error envelopes, safe failures and MCP propagation."""
import io
import json
import sqlite3

import anyio
import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from werkzeug.exceptions import (BadRequest, InternalServerError, NotFound,
                                 RequestEntityTooLarge, default_exceptions)

from inventory.errors import DomainError
from inventory_mcp import InventoryClient, InventoryError, create_server
from test_app import H, app, client, location, payload, uid

PRIVATE_PATH = '__inventory_error_path_79_a8d7e2__/inventory.sqlite3'
PRIVATE_SECRET = '__inventory_error_secret_79_b9e8f3__'
PRIVATE_MESSAGE = f'{PRIVATE_PATH} {PRIVATE_SECRET}'


def assert_error(response, status, code, message, retry='never', details=None):
    assert response.status_code == status
    assert response.mimetype == 'application/json'
    assert response.json == {'error': message, 'code': code, 'retry': retry,
                             'details': details or {}}


@pytest.mark.parametrize('method,path,body,status,code,message', [
    ('GET', '/api/items/{id}', None, 404, 'not_found', '物品不存在'),
    ('GET', '/api/items/{id}/attributes', None, 404, 'not_found', '物品不存在'),
    ('GET', '/api/items/{id}/showcase', None, 404, 'not_found', '物品不存在'),
    ('POST', '/api/items/{id}/recognition', {}, 404, 'not_found', '物品不存在'),
    ('GET', '/api/agent/operations/{id}', None, 404, 'not_found', '操作尚未提交'),
    ('GET', '/api/locations/{id}/qr', None, 404, 'not_found', NotFound.description),
    ('GET', '/photos/missing.preview.jpg', None, 404, 'not_found', NotFound.description),
    ('GET', '/no-such-route', None, 404, 'not_found', NotFound.description),
    ('GET', '/api/items?parameter=voltage', None, 400, 'invalid', '参数筛选需要同时给出 parameter 和 value'),
    ('GET', '/api/attributes/search?value=5', None, 400, 'invalid', '参数筛选需要同时给出 parameter 和 value'),
    ('GET', '/api/attributes/search', None, 400, 'invalid', '请至少给出能力、分类、物品类型或参数'),
    ('POST', '/api/locations', [], 400, 'invalid', '需要 JSON 对象'),
    ('PUT', '/api/items/{id}', {'id': 'different'}, 400, 'invalid', BadRequest.description),
    ('POST', '/api/showcase/photos/invalid', {}, 400, 'invalid', '候选图片来源必须为 reference 或 generated'),
    ('POST', '/api/photos', {}, 400, 'invalid', '请选择照片'),
])
def test_migrated_routes_keep_status_and_message(client, method, path, body, status, code, message):
    response = client.open(path.format(id=uid()), method=method, json=body, headers=H)
    assert_error(response, status, code, message)


@pytest.mark.parametrize('headers,message', [
    ({}, '缺少请求校验标记'),
    ({**H, 'Origin': 'https://other.example'}, '请在应用页面内操作'),
])
def test_request_guards(client, headers, message):
    assert_error(client.post('/api/logout', headers=headers), 403, 'forbidden', message)


def test_login_errors_and_throttle(app):
    client = app.test_client()
    assert_error(client.get('/api/items'), 401, 'auth_required', '请先输入访问口令')
    for _ in range(12):
        assert_error(client.post('/api/login', headers=H, json={'password': 'wrong'}),
                     401, 'auth_required', '访问口令不正确')
    assert_error(client.post('/api/login', headers=H, json={'password': 'wrong'}),
                 429, 'rate_limited', '尝试次数较多，请五分钟后重试', 'wait')


@pytest.mark.parametrize('value', ['file:///invalid', ' file:///invalid\r'])
def test_invalid_public_url(client, location, monkeypatch, value):
    monkeypatch.setenv('INVENTORY_PUBLIC_URL', value)
    assert_error(client.get(f'/api/locations/{location}/qr'), 400, 'invalid', '访问地址配置错误')


def test_recognition_without_photos(client, location):
    record = client.post('/api/items', json=payload(client, location), headers=H).json
    edit = {**record, 'photos': [], 'reason': '移除照片', 'operation_id': uid()}
    assert client.put(f"/api/items/{record['id']}", json=edit, headers=H).status_code == 200
    assert_error(client.post(f"/api/items/{record['id']}/recognition", headers=H),
                 400, 'invalid', '请先添加物品照片')


@pytest.mark.parametrize('raw,status,code,message', [
    (b'invalid image', 400, 'invalid', '请选择 JPEG、PNG、WebP 或 HEIC 照片'),
    (b'x' * (20 * 1024 * 1024 + 1), 413, 'payload_too_large', '单张照片需小于 20 MB'),
])
def test_upload_errors(client, raw, status, code, message):
    response = client.post('/api/photos', data={'photo': (io.BytesIO(raw), 'image.png')}, headers=H)
    assert_error(response, status, code, message)


def test_photo_origins_keep_messages_and_roll_back(client, location):
    def upload(path):
        return client.post(path, data={'photo': (io.BytesIO(b'\x89PNG\r\n\x1a\n'), 'image.png')}, headers=H)
    reference = upload('/api/showcase/photos/reference').json['id']
    assert_error(upload('/api/photos'), 400, 'invalid', '照片来源已确定，不能将实拍、参考图或 AI 生成图互相转换')
    fields = {**payload(client, location), 'photos': [reference]}
    assert_error(client.post('/api/items', json=fields, headers=H), 400, 'invalid',
                 '参考图或 AI 生成图不能用作实拍照片；请通过 /api/photos 上传实拍')
    assert client.get('/api/items').json == []


def test_framework_upload_limit(client, app):
    app.config['MAX_CONTENT_LENGTH'] = 16
    response = client.post('/api/photos', data=b'x' * 17,
                           content_type='multipart/form-data; boundary=limit', headers=H)
    assert_error(response, 413, 'payload_too_large', RequestEntityTooLarge.description)


def test_method_and_range_protocol_headers_survive(client):
    method = client.delete('/api/categories', headers=H)
    assert_error(method, 405, 'method_not_allowed', default_exceptions[405].description)
    assert {'GET', 'HEAD', 'OPTIONS'} <= set(method.headers['Allow'].split(', '))
    ranged = client.get('/static/index.html', headers={'Range': 'bytes=999999999-'})
    assert_error(ranged, 416, 'range_not_satisfiable', default_exceptions[416].description)
    assert ranged.headers['Content-Range'].startswith('bytes */')


def test_integrity_conflict_is_structured_and_private(app, client, monkeypatch, caplog):
    def fail():
        raise sqlite3.IntegrityError(PRIVATE_MESSAGE)
    monkeypatch.setitem(app.view_functions, 'categories', fail)
    assert_error(client.get('/api/categories'), 409, 'integrity_conflict', '记录冲突，请刷新后重试', 'refresh')
    assert PRIVATE_PATH not in caplog.text and PRIVATE_SECRET not in caplog.text


# Handlers run inside handle_user_exception, so TESTING never changes the result;
# check the production setting. OperationalError takes RuntimeError's handler.
@pytest.mark.parametrize('error', [
    RuntimeError(PRIVATE_MESSAGE),
    InternalServerError(PRIVATE_MESSAGE),
    DomainError('internal', PRIVATE_MESSAGE, details={'secret': PRIVATE_SECRET}),
])
def test_500_is_json_and_does_not_disclose_exception(app, client, monkeypatch, caplog, error):
    app.config['TESTING'] = False
    def fail():
        raise error
    monkeypatch.setitem(app.view_functions, 'categories', fail)
    response = client.get('/api/categories')
    assert_error(response, 500, 'internal', '服务暂时出错，请重试', 'same')
    assert type(error).__name__ in caplog.text
    assert PRIVATE_PATH not in caplog.text and PRIVATE_SECRET not in caplog.text
    assert response.headers['X-Content-Type-Options'] == 'nosniff'


def test_all_framework_exceptions_have_json_envelopes(app, client, monkeypatch, api_contract):
    # Replacing the route exercises the shared error boundary, not categories'
    # possible domain errors. The contract hook still checks every envelope.
    # One app serves every status: the boundary keeps no per-request state.
    api_contract['injected_errors'] = True
    for status in sorted(default_exceptions):
        def fail():
            raise default_exceptions[status]()
        monkeypatch.setitem(app.view_functions, 'categories', fail)
        response = client.get('/api/categories')
        assert response.status_code == status
        assert response.is_json, status
        assert set(response.json) == {'error', 'code', 'retry', 'details'}, status
        assert response.json['details'] == {}, status
        assert response.json['error'] == (
            '服务暂时出错，请重试' if status >= 500 else default_exceptions[status].description), status


@pytest.mark.parametrize('code,message,details,legacy', [
    ('version_conflict', '记录已被修改，请重新打开后编辑', {'current': 2}, {}),
    ('location_version_conflict', '位置已被修改，请刷新后重试', {'current': 2}, {'version': 2}),
    ('batch_notes_conflict', '批次内容冲突', {'batch_id': 'original'}, {'batch_id': 'original'}),
    ('location_not_empty', '位置非空', {'count': 1}, {'count': 1}),
    ('audit_stale', '巡检已过期', {'current': 2}, {'current': 2}),
    ('idle_not_candidate', '不再是候选', {'item_id': 'item'}, {'item_id': 'item'}),
])
def test_domain_details_and_legacy_top_level_fields(app, client, monkeypatch, code, message, details, legacy, api_contract):
    api_contract['injected_errors'] = True
    error = DomainError(code, message, details=details)
    def fail():
        raise error
    monkeypatch.setitem(app.view_functions, 'categories', fail)
    response = client.get('/api/categories')
    assert response.status_code == error.status
    assert response.json == {**error.to_dict(), **legacy}


@pytest.mark.parametrize('tool,arguments', [('list_locations', {}), ('get_item', {'item_id': '00000000-0000-0000-0000-000000000001'})])
@pytest.mark.parametrize('code,retry,details,status', [
    ('version_conflict', 'refresh', {'current': 5}, 409),
    ('operation_reused', 'never', {}, 409),
    ('busy', 'wait', {'job': 'job-1'}, 409),
    ('internal', 'same', {}, 500),
])
def test_mcp_error_fields_survive_protocol(tmp_path, tool, arguments, code, retry, details, status):
    body = {'error': '原有中文错误', 'code': code, 'retry': retry, 'details': details}
    def backend(request):
        return httpx.Response(status, json=body)
    client = InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(backend))
    client.authenticated = True
    async def workflow():
        async with create_connected_server_and_client_session(create_server(client)) as session:
            result = await session.call_tool(tool, arguments)
            assert result.isError
            assert result.structuredContent == {**body, 'status': status}
            assert json.loads(result.content[0].text) == result.structuredContent
    try:
        anyio.run(workflow)
    finally:
        client.close()


@pytest.mark.parametrize('body', [None, [], 'not an object', {'error': '原有中文错误'}])
def test_mcp_still_handles_legacy_or_non_json_errors(body):
    response = httpx.Response(400, text='HTML error') if body is None else httpx.Response(400, json=body)
    with pytest.raises(InventoryError, match='HTTP 400:') as caught:
        InventoryClient.check(response)
    assert caught.value.payload is None
    assert str(caught.value) == 'HTTP 400: ' + ('原有中文错误' if isinstance(body, dict) else '库存请求失败')


def test_mcp_preserves_real_backend_500_without_private_data(app, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, 'NO_AUTH', True)
    def fail():
        raise RuntimeError(PRIVATE_MESSAGE)
    monkeypatch.setitem(app.view_functions, 'locations', fail)
    client = InventoryClient('http://inventory.test', tmp_path, httpx.WSGITransport(app))
    async def workflow():
        async with create_connected_server_and_client_session(create_server(client)) as session:
            result = await session.call_tool('list_locations', {})
            assert result.isError
            assert result.structuredContent == {
                'error': '服务暂时出错，请重试', 'code': 'internal',
                'retry': 'same', 'details': {}, 'status': 500}
            assert json.loads(result.content[0].text) == result.structuredContent
    try:
        anyio.run(workflow)
    finally:
        client.close()


# One timeout and one other transport error: there is a single except httpx.HTTPError.
@pytest.mark.parametrize('error_type', [httpx.ConnectError, httpx.ReadTimeout])
@pytest.mark.parametrize('authenticated', [False, True])
def test_mcp_network_failure_has_code_through_protocol(tmp_path, error_type, authenticated):
    def backend(request):
        raise error_type('PRIVATE url token password', request=request)
    client = InventoryClient('http://inventory.test', tmp_path, httpx.MockTransport(backend))
    client.authenticated = authenticated
    async def workflow():
        async with create_connected_server_and_client_session(create_server(client)) as session:
            result = await session.call_tool('list_locations', {})
            assert result.isError
            assert result.structuredContent['code'] == 'transport_unavailable'
            assert result.structuredContent['retry'] == 'wait'
            assert result.structuredContent['details'] == {
                'reason': 'timeout' if issubclass(error_type, httpx.TimeoutException) else 'network'}
            assert json.loads(result.content[0].text) == result.structuredContent
            assert 'PRIVATE' not in result.content[0].text and 'http://' not in result.content[0].text
    try:
        anyio.run(workflow)
    finally:
        client.close()


def test_mcp_http_status_does_not_overwrite_backend_status():
    body = {'error': '原有错误', 'code': 'busy', 'retry': 'wait', 'details': {}, 'status': 'queued'}
    with pytest.raises(InventoryError) as caught:
        InventoryClient.check(httpx.Response(409, json=body))
    assert caught.value.payload == body


@pytest.mark.parametrize('error', [RuntimeError('PRIVATE exception'), InternalServerError('PRIVATE exception')])
def test_safe_server_logs_include_only_frame_locations(app, client, monkeypatch, caplog, error):
    def inner_failure():
        secret_local = 'PRIVATE local'
        raise error
    def route_failure():
        return inner_failure()
    monkeypatch.setitem(app.view_functions, 'categories', route_failure)
    assert client.get('/api/categories').status_code == 500
    record = next(r for r in caplog.records if 'frames=' in r.msg)
    frames = record.args[2]
    assert any(f['function'] == 'inner_failure' for f in frames)
    assert any(f['function'] == 'route_failure' for f in frames)
    assert all(set(f) == {'file', 'line', 'function'} and isinstance(f['line'], int) for f in frames)
    assert 'PRIVATE' not in caplog.text and record.exc_info is None
