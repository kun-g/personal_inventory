"""Local RSA keys and mocked HTTP only; never contact a Cloudflare team."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
import base64
import io
import json
from types import SimpleNamespace
import time
import uuid

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
from PIL import Image
import pytest

from app import create_app
from web import cf_access

TEAM = 'test-team.cloudflareaccess.com'
AUD = 'test-application-audience'
HEADER = 'Cf-Access-Jwt-Assertion'
WRITE = {'X-Inventory-Client': 'web'}


@pytest.fixture(scope='module')
def keys():
    return [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2)]


def jwk(key, kid):
    return {**jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True),
            'kid': kid, 'use': 'sig', 'alg': 'RS256'}


@pytest.fixture
def token(keys):
    def sign(*, key=0, kid='first', claims=None, omit=(), algorithm='RS256', headers=None):
        payload = {'iss': f'https://{TEAM}', 'aud': [AUD], 'nbf': int(time.time()) - 60,
                   'exp': int(time.time()) + 300, 'sub': 'test-user'}
        payload.update(claims or {})
        for name in omit:
            payload.pop(name)
        signing_key = keys[key] if algorithm == 'RS256' else ('x' * 64 if algorithm == 'HS256' else None)
        return jwt.encode(payload, signing_key, algorithm=algorithm,
                          headers={'kid': kid, **(headers or {})})
    return sign


@pytest.fixture
def access(monkeypatch, tmp_path, keys):
    for name in ('INVENTORY_TRUSTED_PROXY', 'INVENTORY_ALLOWED_ORIGINS', 'INVENTORY_HTTPS',
                 'INVENTORY_NO_AUTH', 'INVENTORY_PUBLIC_URL'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('INVENTORY_CF_ACCESS_TEAM_DOMAIN', TEAM)
    monkeypatch.setenv('INVENTORY_CF_ACCESS_AUD', AUD)
    clock = SimpleNamespace(now=1000)
    monkeypatch.setattr(cf_access, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    remote = SimpleNamespace(document={'keys': [jwk(keys[0], 'first')]}, status=200,
                             error=None, raw=None, calls=[])

    @contextmanager
    def stream(method, url, **kwargs):
        remote.calls.append((method, url, kwargs))
        if remote.error:
            raise remote.error
        content = remote.raw if remote.raw is not None else json.dumps(remote.document).encode()
        response = httpx.Response(remote.status, content=content, request=httpx.Request(method, url))
        try:
            yield response
        finally:
            response.close()

    monkeypatch.setattr(cf_access.httpx, 'stream', stream)
    app = create_app(tmp_path / 'inventory', password='test-password', testing=True)
    return SimpleNamespace(app=app, client=app.test_client(), remote=remote, clock=clock,
                           verifier=app.extensions['cf_access'])


def test_valid_access_reads_writes_photos_and_keeps_web_actor(access, token):
    client = access.client
    headers = {HEADER: token(), **WRITE}
    response = client.get('/api/session', headers=headers)
    assert response.json == {'authenticated': True, 'no_auth': False}
    assert 'Set-Cookie' not in response.headers
    assert client.get('/api/items', headers=headers).status_code == 200
    location_id = str(uuid.uuid4())
    assert client.post('/api/locations', headers=headers, json={
        'id': location_id, 'name': '临时位置', 'code': 'TEST'}).status_code == 201
    raw = io.BytesIO()
    Image.new('RGB', (8, 8), 'green').save(raw, format='JPEG')
    photo = client.post('/api/photos', headers=headers,
                        data={'photo': (io.BytesIO(raw.getvalue()), 'test.jpg')}).json
    assert client.get('/photos/' + photo['id'], headers=headers).status_code == 200
    item_id = str(uuid.uuid4())
    response = client.post('/api/items', headers=headers, json={
        'id': item_id, 'operation_id': str(uuid.uuid4()), 'name': '临时物品', 'photos': [photo['id']],
        'quantity': 1, 'precision': 'exact', 'unit': '件', 'location_id': location_id})
    assert response.status_code == 201, response.json
    with access.app.app_context():
        assert access.app.db().execute('SELECT actor FROM history WHERE item_id=?', (item_id,)).fetchone()[0] == 'web'
    assert len(access.remote.calls) == 1
    assert access.remote.calls[0] == ('GET', f'https://{TEAM}/cdn-cgi/access/certs', {
        'timeout': 5, 'trust_env': False, 'follow_redirects': False})
    assert client.get_cookie('session') is None
    assert client.get('/api/session').json['authenticated'] is False
    assert client.get('/api/items').status_code == 401
    assert client.get('/photos/' + photo['id']).status_code == 401


@pytest.mark.parametrize('options', [
    {'key': 1}, {'claims': {'aud': ['another-app']}}, {'claims': {'iss': 'https://wrong.example'}},
    {'claims': {'exp': 1}}, {'claims': {'nbf': 9999999999}},
    {'claims': {'exp': None}}, {'claims': {'nbf': []}}, {'claims': {'exp': float('inf')}},
    {'claims': {'nbf': True}}, {'claims': {'aud': [AUD, 1]}},
    {'omit': ('exp',)}, {'omit': ('nbf',)}, {'omit': ('aud',)}, {'omit': ('iss',)},
    {'algorithm': 'none'}, {'algorithm': 'HS256'}, {'kid': ''}, {'kid': 'unknown'},
])
def test_invalid_assertions_fall_back_to_password(access, token, options):
    headers = {HEADER: token(**options), **WRITE}
    assert access.client.get('/api/session', headers=headers).json['authenticated'] is False
    assert access.client.get('/api/items', headers=headers).status_code == 401
    assert access.client.post('/api/locations', headers=headers, json={}).status_code == 401
    assert access.client.post('/api/login', headers=headers, json={'password': 'test-password'}).status_code == 200
    assert access.client.get('/api/items', headers=headers).status_code == 200


@pytest.mark.parametrize('assertion', ['', 'not.a.jwt', 'x' * 16385, 'a.b.c.d',
    base64.urlsafe_b64encode(b'{"nested":' + b'[' * 1100 + b'0' + b']' * 1100 + b'}').decode() + '.e30.YQ'])
def test_malformed_assertions_and_plain_email_are_not_credentials(access, assertion):
    headers = {HEADER: assertion, 'Cf-Access-Authenticated-User-Email': 'owner@example.com'}
    assert access.client.get('/api/session', headers=headers).json['authenticated'] is False
    assert access.client.get('/api/items', headers=headers).status_code == 401
    assert access.remote.calls == []


def test_access_is_disabled_without_both_settings(monkeypatch, tmp_path, token):
    monkeypatch.delenv('INVENTORY_NO_AUTH', raising=False)
    client = create_app(tmp_path, password='test', testing=True).test_client()
    assert client.get('/api/session', headers={HEADER: token()}).json['authenticated'] is False
    assert client.get('/api/items', headers={HEADER: token()}).status_code == 401


def test_expiration_is_rechecked_and_small_clock_skew_is_allowed(access, token, monkeypatch):
    assertion = token(claims={'aud': ['other-app', AUD]})
    assert access.verifier.authenticates(assertion)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(seconds=400)

    monkeypatch.setattr(jwt.api_jwt, 'datetime', Later)
    assert access.client.get('/api/session', headers={HEADER: assertion}).json['authenticated'] is False
    assert len(access.remote.calls) == 1
    monkeypatch.setattr(jwt.api_jwt, 'datetime', datetime)
    now = int(time.time())
    assert access.verifier.authenticates(token(claims={'exp': now - 10, 'nbf': now - 60}))
    assert access.verifier.authenticates(token(claims={'nbf': now + 10}))
    assert not access.verifier.authenticates(token(claims={'exp': now - 60}))
    assert not access.verifier.authenticates(token(claims={'nbf': now + 60}))


def test_key_rotation_and_unknown_kids_share_one_refresh_budget(access, token, keys):
    assert access.verifier.authenticates(token())
    access.remote.document = {'keys': [jwk(keys[1], 'second')]}
    rotated = token(key=1, kid='second')
    assert not access.verifier.authenticates(rotated)
    for index in range(10):
        assert not access.verifier.authenticates(token(kid=f'unknown-{index}'))
    assert len(access.remote.calls) == 1
    access.clock.now += 60
    assert access.verifier.authenticates(rotated)
    assert not access.verifier.authenticates(token())
    assert len(access.remote.calls) == 2
    access.clock.now += 60
    assert not access.verifier.authenticates(token(kid='missing'))
    assert len(access.remote.calls) == 3


def test_cache_expiry_failure_and_recovery(access, token):
    assertion = token()
    assert access.verifier.authenticates(assertion)
    access.remote.error = httpx.ConnectError('offline')
    access.clock.now += 3599
    assert access.verifier.authenticates(assertion)
    assert len(access.remote.calls) == 1
    access.clock.now += 1
    assert not access.verifier.authenticates(assertion)
    assert not access.verifier.authenticates(assertion)
    assert len(access.remote.calls) == 2
    access.remote.error = None
    access.clock.now += 60
    assert access.verifier.authenticates(assertion)
    assert len(access.remote.calls) == 3


def test_concurrent_cold_cache_fetches_once(access, token):
    assertion = token()
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(access.verifier.authenticates, [assertion] * 16))
    assert len(access.remote.calls) == 1


@pytest.mark.parametrize('failure', ['timeout', '503', '302', 'json', 'oversize', 'array', 'keys',
                                    'empty', 'entry', 'key', 'duplicate', 'non-rsa', 'private', 'nested'])
def test_jwks_failures_do_not_500_or_grant_access(access, token, failure):
    remote = access.remote
    if failure == 'timeout':
        remote.error = httpx.ReadTimeout('unavailable')
    elif failure in ('503', '302'):
        remote.status = int(failure)
    elif failure == 'json':
        remote.raw = b'not json'
    elif failure == 'oversize':
        remote.raw = b' ' * (cf_access.AccessJWT.MAX_JWKS_BYTES + 1)
    elif failure == 'array':
        remote.document = []
    elif failure == 'keys':
        remote.document = {'keys': 'invalid'}
    elif failure == 'empty':
        remote.document = {'keys': []}
    elif failure == 'entry':
        remote.document = {'keys': [1]}
    elif failure == 'key':
        remote.document['keys'][0]['n'] = 'invalid'
        remote.document['keys'][0]['e'] = None
    elif failure == 'duplicate':
        remote.document['keys'] *= 2
    elif failure == 'private':
        remote.document['keys'][0]['d'] = 'invalid'
    elif failure == 'nested':
        remote.raw = b'[' * 1100 + b'0' + b']' * 1100
    else:
        remote.document['keys'][0]['kty'] = 'oct'
    headers = {HEADER: token(headers={'jku': 'https://untrusted.example/keys'})}
    assert access.client.get('/api/session', headers=headers).json['authenticated'] is False
    assert access.client.get('/api/items', headers=headers).status_code == 401
    assert len(remote.calls) == 1
    assert access.client.post('/api/login', headers=WRITE, json={'password': 'test-password'}).status_code == 200
    assert access.client.get('/api/items').status_code == 200


def test_access_keeps_origin_marker_and_secure_cookie_guards(access, token, monkeypatch, tmp_path):
    monkeypatch.setenv('INVENTORY_HTTPS', '1')
    monkeypatch.setenv('INVENTORY_ALLOWED_ORIGINS', 'https://allowed.example')
    client = create_app(tmp_path / 'secure', password='test', testing=True).test_client()
    headers = {HEADER: token()}
    payload = {'id': str(uuid.uuid4()), 'name': '测试', 'code': 'TEST'}
    assert client.post('/api/locations', json=payload, headers=headers).status_code == 403
    headers.update(WRITE)
    assert client.post('/api/locations', json=payload, headers={**headers, 'Origin': 'https://evil.example'}).status_code == 403
    assert client.post('/api/locations', json=payload, headers={**headers, 'Origin': 'https://allowed.example'}).status_code == 201
    response = client.post('/api/login', headers=headers, json={'password': 'test'})
    cookie = response.headers['Set-Cookie']
    assert all(value in cookie for value in ('Secure', 'HttpOnly', 'SameSite=Strict'))


@pytest.mark.parametrize('team,audience', [(TEAM, ''), ('', AUD), (TEAM, '   ')])
def test_partial_configuration_fails_before_creating_data(monkeypatch, tmp_path, team, audience):
    monkeypatch.setenv('INVENTORY_CF_ACCESS_TEAM_DOMAIN', team)
    monkeypatch.setenv('INVENTORY_CF_ACCESS_AUD', audience)
    with pytest.raises(ValueError, match='必须同时设置'):
        create_app(tmp_path / 'absent', password='test', testing=True)
    assert not (tmp_path / 'absent').exists()


@pytest.mark.parametrize('team', ['https://' + TEAM, TEAM + '/path', 'localhost:8765',
                                TEAM + '.evil.example', 'user@' + TEAM, '../' + TEAM])
def test_invalid_team_domain_is_rejected(monkeypatch, tmp_path, team):
    monkeypatch.setenv('INVENTORY_CF_ACCESS_TEAM_DOMAIN', team)
    monkeypatch.setenv('INVENTORY_CF_ACCESS_AUD', AUD)
    with pytest.raises(ValueError, match='INVENTORY_CF_ACCESS_TEAM_DOMAIN'):
        create_app(tmp_path / 'absent', password='test', testing=True)
    assert not (tmp_path / 'absent').exists()


def test_access_configuration_is_incompatible_with_no_auth(monkeypatch, tmp_path):
    monkeypatch.setenv('INVENTORY_CF_ACCESS_TEAM_DOMAIN', TEAM)
    monkeypatch.setenv('INVENTORY_CF_ACCESS_AUD', AUD)
    monkeypatch.setenv('INVENTORY_NO_AUTH', '1')
    with pytest.raises(ValueError, match='关闭 INVENTORY_NO_AUTH'):
        create_app(tmp_path / 'absent', password='test', testing=True)
    assert not (tmp_path / 'absent').exists()
