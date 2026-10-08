"""Unit tests must never send inventory images or credentials to a real API."""
import urllib.request

import pytest


@pytest.fixture(autouse=True)
def isolated_vision_http(monkeypatch):
    for name in ('INVENTORY_ANTHROPIC_API_KEY', 'INVENTORY_ANTHROPIC_BASE_URL', 'INVENTORY_VISION_MODEL'):
        monkeypatch.delenv(name, raising=False)
    unexpected = []

    def blocked(*args, **kwargs):
        unexpected.append(True)
        raise AssertionError('Tests must supply a fake HTTP response')

    monkeypatch.setattr(urllib.request, 'urlopen', blocked)
    yield
    assert not unexpected, 'A test attempted an unmocked HTTP request'
