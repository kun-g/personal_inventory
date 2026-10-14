"""External access uses temporary data, fake models and local ephemeral ports only."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import uuid

import httpx
import pytest
from flask import request

from app import create_app

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = 'https://inventory.guokun.xyz'
H = {'X-Inventory-Client': 'web'}
TUNNEL_HEADERS = {'Host': 'inventory.guokun.xyz', 'X-Forwarded-Proto': 'https'}
ACCESS_ENV = ('INVENTORY_TRUSTED_PROXY', 'INVENTORY_ALLOWED_ORIGINS', 'INVENTORY_HTTPS',
              'INVENTORY_NO_AUTH', 'INVENTORY_PUBLIC_URL', 'INVENTORY_HOST')


@pytest.fixture(autouse=True)
def clean_access_env(monkeypatch):
    for key in ACCESS_ENV:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def app_factory(tmp_path, fake_model):
    def make():
        app = create_app(tmp_path / 'data', password='test-password', testing=True)
        app.model_context.model = fake_model
        return app
    return make


def location():
    return {'id': str(uuid.uuid4()), 'name': '临时测试位置', 'code': 'TEST'}


@pytest.mark.parametrize('enabled,peer,expected', [
    (False, '127.0.0.1', 403), (True, '127.0.0.1', 201),
    (True, '::1', 201), (True, '192.168.1.5', 403), (True, '198.51.100.2', 403),
])
def test_proxy_trust_login_and_write(monkeypatch, app_factory, enabled, peer, expected):
    monkeypatch.setenv('INVENTORY_TRUSTED_PROXY', '1' if enabled else '0')
    app = app_factory()
    client = app.test_client()
    headers = {**H, **TUNNEL_HEADERS, 'Origin': PUBLIC}
    environ = {'REMOTE_ADDR': peer}
    response = client.post('/api/login', json={'password': 'test-password'},
                           headers=headers, environ_overrides=environ)
    assert response.status_code == (200 if expected == 201 else 403)
    # Authenticate the failed-proxy cases locally so writes test Origin, not auth.
    if expected == 403:
        assert client.post('/api/login', json={'password': 'test-password'},
                           headers={**H, **TUNNEL_HEADERS}).status_code == 200
    payload = location()
    response = client.post('/api/locations', json=payload, headers=headers, environ_overrides=environ)
    assert response.status_code == expected
    ids = {item['id'] for item in client.get('/api/locations', headers=TUNNEL_HEADERS).json}
    assert (payload['id'] in ids) == (expected == 201)


def test_only_last_proxy_proto_is_trusted_host_is_preserved(monkeypatch, app_factory):
    monkeypatch.setenv('INVENTORY_TRUSTED_PROXY', '1')
    app = app_factory()

    @app.get('/proxy-observation')
    def observation():
        return {'host': request.host_url, 'peer': request.remote_addr, 'prefix': request.script_root}

    headers = {**TUNNEL_HEADERS, 'X-Forwarded-Proto': 'http, https',
               'X-Forwarded-Host': 'inventory.guokun.xyz, evil.example',
               'X-Forwarded-For': '203.0.113.100', 'X-Forwarded-Port': '666',
               'X-Forwarded-Prefix': '/evil', 'Forwarded': 'proto=http;host=evil.example'}
    client = app.test_client()
    assert client.get('/proxy-observation', headers=headers).json == {
        'host': PUBLIC + '/', 'peer': '127.0.0.1', 'prefix': ''}
    assert client.get('/proxy-observation', headers=headers,
                      environ_overrides={'REMOTE_ADDR': '192.168.1.5'}).json == {
        'host': PUBLIC.replace('https:', 'http:') + '/', 'peer': '192.168.1.5', 'prefix': ''}


@pytest.mark.parametrize('forwarded_host', ['evil.example', 'inventory.guokun.xyz, evil.example'])
@pytest.mark.parametrize('allowlist', [False, True])
def test_forwarded_host_cannot_make_attacker_origin_same_origin(monkeypatch, app_factory,
                                                              forwarded_host, allowlist):
    monkeypatch.setenv('INVENTORY_TRUSTED_PROXY', '1')
    if allowlist:
        monkeypatch.setenv('INVENTORY_ALLOWED_ORIGINS', PUBLIC)
    client = app_factory().test_client()
    # Valid tunnel traffic uses the routed Host and needs no X-Forwarded-Host.
    assert client.post('/api/login', json={'password': 'test-password'},
                       headers={**H, **TUNNEL_HEADERS, 'Origin': PUBLIC}).status_code == 200
    headers = {**H, **TUNNEL_HEADERS, 'X-Forwarded-Host': forwarded_host,
               'Origin': 'https://evil.example'}
    assert client.post('/api/login', json={'password': 'test-password'}, headers=headers).status_code == 403
    payload = location()
    assert client.post('/api/locations', json=payload, headers=headers).status_code == 403
    ids = {item['id'] for item in client.get('/api/locations', headers=TUNNEL_HEADERS).json}
    assert payload['id'] not in ids


@pytest.mark.parametrize('origin', [
    'https://evil.example', PUBLIC + '.evil.example', PUBLIC + ':444',
    PUBLIC.replace('https:', 'http:'), PUBLIC + '/', PUBLIC + '/path',
    PUBLIC + '@evil.example', 'null', PUBLIC + ' https://evil.example',
])
def test_foreign_origins_rejected_for_login_and_writes(monkeypatch, app_factory, origin):
    monkeypatch.setenv('INVENTORY_TRUSTED_PROXY', '1')
    monkeypatch.setenv('INVENTORY_ALLOWED_ORIGINS', PUBLIC)
    client = app_factory().test_client()
    assert client.post('/api/login', json={'password': 'test-password'}, headers=H).status_code == 200
    headers = {**H, **TUNNEL_HEADERS, 'Origin': origin}
    assert client.post('/api/login', json={'password': 'test-password'}, headers=headers).status_code == 403
    assert client.post('/api/locations', json=location(), headers=headers).status_code == 403


def test_allowlist_adds_exact_origins_without_bypassing_other_guards(monkeypatch, app_factory):
    second = 'https://second.example:8443'
    monkeypatch.setenv('INVENTORY_ALLOWED_ORIGINS', f' {PUBLIC}, {second} ')
    client = app_factory().test_client()
    assert client.post('/api/login', json={'password': 'wrong'}, headers={**H, 'Origin': PUBLIC}).status_code == 401
    assert client.post('/api/locations', json=location(), headers={**H, 'Origin': PUBLIC}).status_code == 401
    for origin in (PUBLIC, second, 'http://localhost'):
        assert client.post('/api/login', json={'password': 'test-password'},
                           headers={**H, 'Origin': origin}).status_code == 200
    assert client.post('/api/locations', json=location(), headers={'Origin': PUBLIC}).status_code == 403
    assert client.post('/api/locations', json=location(), headers={**H, 'Origin': second}).status_code == 201
    assert client.post('/api/logout', headers={**H, 'Origin': 'https://second.example'}).status_code == 403


def test_public_url_does_not_implicitly_allow_origin(monkeypatch, app_factory):
    monkeypatch.setenv('INVENTORY_PUBLIC_URL', PUBLIC)
    client = app_factory().test_client()
    assert client.post('/api/login', json={'password': 'test-password'}, headers={**H, 'Origin': PUBLIC}).status_code == 403


@pytest.mark.parametrize('value', [
    '*', 'https://*.example', 'null', 'example.com', PUBLIC + '/', PUBLIC + '/path',
    PUBLIC + '?query', PUBLIC + '?', PUBLIC + '#', 'https://user:password@example.com',
    'https://@example.com', 'https://example.com:bad', 'https://example.com:99999',
    'https://example.com:', 'https://', 'https://[invalid', PUBLIC + ',',
    PUBLIC + ' https://second.example', 'https://exam\tple.com', 'https://exam%70le.com',
])
def test_invalid_allowlist_fails_before_data_initialization(monkeypatch, tmp_path, value):
    monkeypatch.setenv('INVENTORY_ALLOWED_ORIGINS', value)
    with pytest.raises(ValueError, match='INVENTORY_ALLOWED_ORIGINS'):
        create_app(tmp_path / 'not-created', password='test', testing=True)
    assert not (tmp_path / 'not-created').exists()


@pytest.mark.parametrize('key,value', [
    ('INVENTORY_TRUSTED_PROXY', '1'), ('INVENTORY_ALLOWED_ORIGINS', PUBLIC),
    ('INVENTORY_HTTPS', '1'), ('INVENTORY_PUBLIC_URL', PUBLIC),
    ('INVENTORY_PUBLIC_URL', 'http://inventory.guokun.xyz'),
    ('INVENTORY_PUBLIC_URL', 'http://8.8.8.8'),
])
def test_no_auth_external_configuration_refused(monkeypatch, tmp_path, key, value):
    monkeypatch.setenv('INVENTORY_NO_AUTH', '1')
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match='外网访问必须启用访问口令'):
        create_app(tmp_path / 'not-created', password='test', testing=True)
    assert not (tmp_path / 'not-created').exists()


# An empty public URL equals an unset one: test_app's no-auth test covers it.
@pytest.mark.parametrize('public', ['http://localhost:8766', 'http://127.0.0.1:8766',
                                    'http://192.168.1.5:8766', 'http://[::1]:8766'])
def test_local_no_auth_still_allowed(monkeypatch, app_factory, public):
    monkeypatch.setenv('INVENTORY_NO_AUTH', '1')
    monkeypatch.setenv('INVENTORY_PUBLIC_URL', public)
    client = app_factory().test_client()
    assert client.get('/api/session').json == {'authenticated': True, 'no_auth': True}
    assert client.post('/api/locations', json=location(), headers=H).status_code == 201


@pytest.mark.parametrize('secure', [False, True])
def test_cookie_security_is_fixed_and_browser_respects_https(monkeypatch, app_factory, secure):
    monkeypatch.setenv('INVENTORY_HTTPS', '1' if secure else '0')
    monkeypatch.setenv('INVENTORY_TRUSTED_PROXY', '1')
    app = app_factory()
    # HTTPX enforces Secure on its cookie jar; Flask's test client does not.
    with httpx.Client(transport=httpx.WSGITransport(app), base_url=PUBLIC) as client:
        response = client.post('/api/login', json={'password': 'test-password'}, headers={**H, 'Origin': PUBLIC})
        assert response.status_code == 200
        cookie = response.headers['set-cookie']
        assert ('; Secure' in cookie) is secure
        assert 'HttpOnly' in cookie and 'SameSite=Strict' in cookie
        assert 'Domain=' not in cookie
        assert client.get('/api/session').json()['authenticated'] is True
        assert client.post('/api/locations', json=location(), headers={**H, 'Origin': PUBLIC}).status_code == 201
        # Spoofing the scheme never downgrades the cookie configuration.
        response = client.post('/api/login', json={'password': 'test-password'},
                               headers={**H, 'X-Forwarded-Proto': 'http'})
        assert ('; Secure' in response.headers['set-cookie']) is secure
        assert client.get(PUBLIC.replace('https:', 'http:') + '/api/session').json()['authenticated'] is (not secure)
        response = client.post('/api/logout', headers=H)
        assert ('; Secure' in response.headers['set-cookie']) is secure
        assert client.get('/api/session').json()['authenticated'] is False


def test_default_lan_login_and_write(app_factory):
    app = app_factory()
    assert app.config['TRUSTED_PROXY'] is False
    assert app.config['SESSION_COOKIE_SECURE'] is False
    with httpx.Client(transport=httpx.WSGITransport(app, remote_addr='192.168.1.6'),
                      base_url='http://192.168.1.5:8766') as client:
        headers = {**H, 'Origin': 'http://192.168.1.5:8766'}
        assert client.post('/api/login', json={'password': 'test-password'}, headers=headers).status_code == 200
        assert client.get('/api/session').json()['authenticated'] is True
        assert client.post('/api/locations', json=location(), headers=headers).status_code == 201


# An empty or whitespace-only value equals an unset one: the QR code points at the
# requesting host. Surrounding whitespace, such as the \r of a CRLF line, is stripped first.
@pytest.mark.parametrize('configured,expected', [
    (PUBLIC, PUBLIC), (None, 'http://192.168.1.5:8766'), ('', 'http://192.168.1.5:8766'),
    ('   ', 'http://192.168.1.5:8766'), ('\r', 'http://192.168.1.5:8766'),
    (' \t\r\n ', 'http://192.168.1.5:8766'), (PUBLIC + '\r', PUBLIC), (' ' + PUBLIC + '/\r', PUBLIC),
])
def test_qr_uses_configured_external_url_or_the_request_host(monkeypatch, app_factory, configured, expected):
    if configured is not None:
        monkeypatch.setenv('INVENTORY_PUBLIC_URL', configured)
    client = app_factory().test_client()
    host = dict(headers=H, base_url='http://192.168.1.5:8766')
    assert client.post('/api/login', json={'password': 'test-password'}, **host).status_code == 200
    payload = location()
    assert client.post('/api/locations', json=payload, **host).status_code == 201
    import app as app_module
    real_make = app_module.qrcode.make
    encoded = []

    def capture(value):
        encoded.append(value)
        return real_make(value)

    monkeypatch.setattr(app_module.qrcode, 'make', capture)
    assert client.get(f'/api/locations/{payload["id"]}/qr', **host).status_code == 200
    assert encoded == [expected + '/?location=' + payload['id']]


@pytest.mark.parametrize('trusted', [False, True])
def test_real_waitress_entrypoint_keeps_proxy_headers_only_when_enabled(tmp_path,
                                                                      httpx_allowed_hosts, trusted):
    httpx_allowed_hosts.add('127.0.0.1')
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    assert port != 8765
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'access-code.txt').write_text('test-password')
    env = {key: value for key, value in os.environ.items() if not key.startswith('INVENTORY_')}
    env.update(INVENTORY_DATA=str(data), INVENTORY_TRUSTED_PROXY='1' if trusted else '0', INVENTORY_HTTPS='1')
    with (tmp_path / 'server.log').open('w+') as log:
        process = subprocess.Popen([sys.executable, str(ROOT / 'app.py'), '--port', str(port)],
                                   env=env, stdout=log, stderr=log)
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=5) as client:
                deadline = time.monotonic() + 15
                while True:
                    assert process.poll() is None, 'temporary Waitress process exited'
                    try:
                        if client.get('/api/session').status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    assert time.monotonic() < deadline, 'temporary Waitress did not become ready'
                    time.sleep(.05)
                headers = {**H, **TUNNEL_HEADERS, 'Origin': PUBLIC}
                response = client.post('/api/login', json={'password': 'test-password'}, headers=headers)
                assert response.status_code == (200 if trusted else 403)
                if trusted:
                    assert '; Secure' in response.headers['set-cookie']
                    # Simulate cloudflared forwarding a browser's HTTPS cookie
                    # over its local HTTP connection, not an HTTP browser login.
                    headers['Cookie'] = 'session=' + response.cookies['session']
                    assert client.post('/api/locations', json=location(), headers=headers).status_code == 201
                    assert client.post('/api/logout', headers={**headers, 'Origin': PUBLIC + '.evil.example'}).status_code == 403
                    for forwarded_host in ('evil.example', 'inventory.guokun.xyz, evil.example'):
                        attack = {**headers, 'X-Forwarded-Host': forwarded_host, 'Origin': 'https://evil.example'}
                        assert client.post('/api/login', json={'password': 'test-password'}, headers=attack).status_code == 403
                        assert client.post('/api/locations', json=location(), headers=attack).status_code == 403
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@pytest.mark.parametrize('launcher', ['start.command', 'start-dev.command'])
@pytest.mark.parametrize('external', [False, True])
def test_launchers_export_config_preserve_public_url_and_select_bind(tmp_path, launcher, external):
    for name in ('start.command', 'start-dev.command'):
        shutil.copy2(ROOT / name, tmp_path / name)
    python = tmp_path / '.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.write_text(f'#!{sys.executable}\nimport json, os, sys\n'
                      'print(json.dumps({"args": sys.argv[1:], "env": '
                      '{k: v for k, v in os.environ.items() if k.startswith("INVENTORY_")}}))\n')
    python.chmod(0o700)
    config = 'INVENTORY_PORT=9876\n'
    if external:
        config += (f'INVENTORY_PUBLIC_URL={PUBLIC}\nINVENTORY_TRUSTED_PROXY=1\n'
                   f'INVENTORY_HTTPS=1\nINVENTORY_ALLOWED_ORIGINS={PUBLIC}\nINVENTORY_NO_AUTH=0\n')
    (tmp_path / '.inventory.env').write_text(config)
    env = {key: value for key, value in os.environ.items() if not key.startswith('INVENTORY_')}
    result = subprocess.run(['zsh', str(tmp_path / launcher)], env=env, capture_output=True, text=True, check=True)
    captured = json.loads(result.stdout.splitlines()[-1])
    assert captured['args'] == ['app.py', '--host', '127.0.0.1' if external else '0.0.0.0',
                                '--port', '9876'] + (['--reload'] if launcher == 'start-dev.command' else [])
    assert captured['env']['INVENTORY_PORT'] == '9876'
    if external:
        assert captured['env']['INVENTORY_PUBLIC_URL'] == PUBLIC
        assert captured['env']['INVENTORY_ALLOWED_ORIGINS'] == PUBLIC
        assert captured['env']['INVENTORY_HTTPS'] == '1'
        assert captured['env']['INVENTORY_NO_AUTH'] == '0'
    else:
        assert captured['env']['INVENTORY_PUBLIC_URL'].startswith('http://')
        assert captured['env']['INVENTORY_PUBLIC_URL'].endswith(':9876')
