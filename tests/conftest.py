"""Unit tests must never send inventory images or credentials to a real API."""
import urllib.request
import http.client
import os

import pytest
from inventory.models import anthropic as recognition
from inventory.models.fake import FakeVisionModel
from inventory.context import Context
import book_lookup
from collections import Counter

_contract_exchanges = Counter()


@pytest.fixture(autouse=True)
def api_contract(monkeypatch):
    """Check every actual API exchange without installing production validation.

    process_response also sees MCP tests using WSGITransport or a temporary HTTP
    server. Collect violations and fail teardown so an assertion cannot be caught
    by the application's 500 boundary and disguised as a valid error response.
    """
    from flask import Flask, request
    from contract.validation import validate_exchange
    original = Flask.process_response
    failures = []
    options = {'injected_errors': False}

    def checked(app, response):
        response = original(app, response)
        try:
            result = validate_exchange(request, response, **options)
            if result:
                _contract_exchanges[result] += 1
        except Exception as error:
            failures.append(f'{request.method} {request.path}: {error}')
        return response

    monkeypatch.setattr(Flask, 'process_response', checked)
    yield options
    assert not failures, '\n\n'.join(failures)


def pytest_terminal_summary(terminalreporter):
    if _contract_exchanges:
        successes = {name for kind, name in _contract_exchanges if kind == 'success'}
        terminalreporter.write_line(
            f'API contract: {sum(_contract_exchanges.values())} exchanges checked, '
            f'{len(successes)} operations with successful response samples')


@pytest.fixture(autouse=True)
def isolated_vision_http(monkeypatch, httpx_allowed_hosts):
    for name in ('INVENTORY_CF_ACCESS_TEAM_DOMAIN', 'INVENTORY_CF_ACCESS_AUD'):
        monkeypatch.delenv(name, raising=False)
    # Ignore every inherited proxy spelling; proxy tests supply only fake values.
    for name in tuple(os.environ):
        if name.lower().endswith('_proxy'):
            monkeypatch.delenv(name, raising=False)
    for name in ('INVENTORY_ANTHROPIC_API_KEY', 'INVENTORY_ANTHROPIC_BASE_URL', 'INVENTORY_VISION_MODEL',
                 'INVENTORY_LIVE_MODEL', 'INVENTORY_GOOGLE_BOOKS_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    unexpected = []

    def blocked(*args, **kwargs):
        unexpected.append(True)
        raise AssertionError('Tests must supply a fake HTTP response')

    monkeypatch.setattr(urllib.request, 'urlopen', blocked)
    original_open = recognition._open
    monkeypatch.setattr(recognition, '_open', blocked)
    monkeypatch.setattr(book_lookup, 'catalog_client', blocked)
    monkeypatch.setattr(http.client.HTTPConnection, 'connect', blocked)
    monkeypatch.setattr(http.client.HTTPSConnection, 'connect', blocked)
    # Mock/WSGI transports and explicitly mocked socket backends stay usable.
    # Intercept HTTPX's actual network boundary, including environment proxies.
    from httpcore._backends.sync import SyncBackend
    from httpcore._backends.auto import AutoBackend
    sync_connect, async_connect = SyncBackend.connect_tcp, AutoBackend.connect_tcp

    def checked_connect(self, host, port, **kwargs):
        if host not in httpx_allowed_hosts or port == 8765:
            return blocked()
        return sync_connect(self, host, port, **kwargs)

    async def checked_async_connect(self, host, port, **kwargs):
        if host not in httpx_allowed_hosts or port == 8765:
            return blocked()
        return await async_connect(self, host, port, **kwargs)

    monkeypatch.setattr(SyncBackend, 'connect_tcp', checked_connect)
    monkeypatch.setattr(AutoBackend, 'connect_tcp', checked_async_connect)
    monkeypatch.setattr(SyncBackend, 'connect_unix_socket', blocked)
    monkeypatch.setattr(AutoBackend, 'connect_unix_socket', blocked)
    yield original_open
    assert not unexpected, 'A test attempted an unmocked HTTP request'


@pytest.fixture(autouse=True)
def cheap_password_hash(monkeypatch):
    """Hash test passwords with one PBKDF2 round; production keeps werkzeug's default.

    Every create_app hashes its password and every login checks it; the scrypt
    default was the largest cost in test setup. check_password_hash reads the
    method from the hash, so login tests still verify real passwords.
    """
    import app as app_module
    from functools import partial
    from werkzeug.security import generate_password_hash
    monkeypatch.setattr(app_module, 'generate_password_hash',
                        partial(generate_password_hash, method='pbkdf2:sha256:1'))


@pytest.fixture(autouse=True)
def fake_model_misuse(monkeypatch):
    """Fail a test that called a FakeVisionModel with no reply left or none given.

    The fake raises AssertionError, but a background job's broad except turns that
    into a failed job and the test can still pass. Every fake created during the
    test records its misuses; check them at teardown.
    """
    created = []
    original = FakeVisionModel.__init__

    def tracked(self, *args, **kwargs):
        original(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(FakeVisionModel, '__init__', tracked)
    yield
    misuses = [reason for model in created for reason in model.misuses]
    assert not misuses, '\n'.join(misuses)


@pytest.fixture
def httpx_allowed_hosts():
    return set()


@pytest.fixture
def fake_model():
    return FakeVisionModel()


@pytest.fixture
def model_context(fake_model, tmp_path, request):
    if 'app' in request.fixturenames:
        return request.getfixturevalue('app').model_context
    return Context(None, model=fake_model, data_dir=tmp_path)
