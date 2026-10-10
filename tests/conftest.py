"""Unit tests must never send inventory images or credentials to a real API."""
import urllib.request
import http.client
import os

import pytest
from inventory.models import anthropic as recognition
from inventory.models.fake import FakeVisionModel
from inventory.context import Context
import book_lookup


@pytest.fixture(autouse=True)
def isolated_vision_http(monkeypatch):
    # Ignore every inherited proxy spelling; proxy tests supply only fake values.
    for name in tuple(os.environ):
        if name.lower().endswith('_proxy'):
            monkeypatch.delenv(name, raising=False)
    for name in ('INVENTORY_ANTHROPIC_API_KEY', 'INVENTORY_ANTHROPIC_BASE_URL', 'INVENTORY_VISION_MODEL', 'INVENTORY_GOOGLE_BOOKS_API_KEY'):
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
    yield original_open
    assert not unexpected, 'A test attempted an unmocked HTTP request'


@pytest.fixture
def fake_model():
    return FakeVisionModel()


@pytest.fixture
def model_context(fake_model, tmp_path, request):
    if 'app' in request.fixturenames:
        return request.getfixturevalue('app').model_context
    return Context(None, model=fake_model, data_dir=tmp_path)
