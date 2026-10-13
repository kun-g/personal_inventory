"""Regression cases from PR #44's consolidated reviews; no external network."""
from inventory.models.fake import FakeVisionModel
import copy
import json
import logging
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import anyio
import httpx
import pytest

import book_lookup
from inventory.context import Context
from inventory.errors import DomainError
from inventory.items.books import ApplyBookCandidate, SaveBookLookup, INACTIVE_LOOKUPS_PER_BOOK
from inventory.operations import apply
from test_app import app, client, location, H, uid
from test_book_isbn import ISBN, acceptance, book, fact, gb_data, lookup, ol_data, photo_doc

REAL_CATALOG_CLIENT = book_lookup.catalog_client


def distinct_catalog_results(monkeypatch):
    """Keep retention/rollback tests about different still-reviewable candidates."""
    original = book_lookup.BookCatalog.lookup
    sequence = iter(range(1000))
    def varied(self, isbn):
        candidates, attempts = original(self, isbn)
        title = candidates[0]['document']['parameters']['title']
        title['value'] += f'（书目修订 {next(sequence)}）'
        title['evidence'] = title['value']
        return candidates, attempts
    monkeypatch.setattr(book_lookup.BookCatalog, 'lookup', varied)


def set_facts(client, item, parameters):
    response = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '用户核对',
        'document': {'capabilities': [], 'parameters': parameters}})
    assert response.status_code == 200


@pytest.mark.parametrize('actor', ['web', 'mcp'])
def test_same_confirmed_facts_survive_lookup_acceptance(app, client, location, monkeypatch, actor):
    item = book(client, location)
    old = {'isbn': fact('ISBN 978-7-111-63615-1', 'user', 'confirmed'),
           'author': fact('张在旺', 'user', 'confirmed')}
    set_facts(client, item, old)
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    found = lookup(client, item).json
    assert found['candidates'][0]['conflicts'] == []
    with app.app_context():
        result = apply(Context(app.db(), actor=actor), ApplyBookCandidate(acceptance(found), target=item['id']))
    assert all(result['document']['parameters'][key] == value for key, value in old.items())


# user is confirmed by source and confidence, datasheet by confidence only, like record.
@pytest.mark.parametrize('key,value', [('author', '另一位作者'), ('isbn', '9780306406157')])
@pytest.mark.parametrize('source', ['user', 'datasheet'])
def test_confirmed_conflicts_require_explicit_web_overwrite_and_deny_mcp(app, client, location, monkeypatch, key, value, source):
    item = book(client, location, model='图书')
    original = {key: fact(value, source, 'confirmed')}
    set_facts(client, item, original)
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    found = lookup(client, item).json
    assert found['candidates'][0]['conflicts'] == [key]
    assert found['current_parameters'] == original
    request = acceptance(found, fields=list(dict.fromkeys(['isbn', key])))
    route = f'/api/items/{item["id"]}/book-lookup/apply'
    denied = client.post(route, headers=H, json=request)
    assert denied.status_code == 400 and denied.json['details']['field'] == key
    denied = client.post(route.replace('/api/', '/api/agent/'), headers=H,
                         json={**request, 'overwrite_fields': [key]})
    assert denied.status_code == 403 and denied.json['details']['field'] == key
    state = client.get(f'/api/items/{item["id"]}/attributes').json
    assert state['version'] == 1 and state['document']['parameters'] == original
    accepted = client.post(route, headers=H, json={**request, 'overwrite_fields': [key]})
    assert accepted.status_code == 200
    assert accepted.json['document']['parameters'][key]['confidence'] == 'unverified'
    assert client.post(route, headers=H, json={**request, 'overwrite_fields': [key]}).headers['X-Inventory-Replayed'] == 'true'


BAD_PHOTOS = [[], {'parameters': []}, {}, {'parameters': {'title': {
    'value': 'secret', 'source': [], 'confidence': 'read', 'evidence': 'secret'}}},
    {'parameters': {'title': []}}, {'parameters': {}, 'capabilities': {}},
    {'parameters': {'title': {'value': {}, 'source': 'photo', 'confidence': 'read'}}}]


def assert_no_apply(client, item, found):
    assert found['candidates'] == [] and found['status'] == 'unavailable'
    state = client.get(f'/api/items/{item["id"]}/attributes').json
    assert state['version'] == 0
    response = client.post(f'/api/items/{item["id"]}/book-lookup/apply', headers=H, json={
        'operation_id': uid(), 'lookup_id': found['id'], 'candidate_index': 0, 'fields': ['isbn'], 'reason': 'bad'})
    assert response.status_code == 400
    assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0


@pytest.mark.parametrize('raw', BAD_PHOTOS)
def test_malformed_photo_is_explicit_and_cannot_be_applied(app, client, location, monkeypatch, raw):
    calls = []
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'mock-only')
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: calls.append(url) or {})
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: copy.deepcopy(raw))
    item = book(client, location)
    response = lookup(client, item)
    assert response.status_code == 200
    found = response.json
    assert len(calls) == 2
    assert [a['status'] for a in found['attempts']] == ['not_found', 'not_found', 'invalid_response']
    assert 'secret' not in json.dumps(found)
    assert_no_apply(client, item, found)


@pytest.mark.parametrize('error', [TypeError('secret'), RecursionError('secret')])
def test_photo_normalization_errors_are_redacted(app, client, location, monkeypatch, error):
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: {})
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: photo_doc())
    def invalid(*args):
        raise error
    monkeypatch.setattr(book_lookup, 'accept_extraction', invalid)
    item = book(client, location)
    found = lookup(client, item).json
    assert found['attempts'][-1]['status'] == 'invalid_response'
    assert 'secret' not in json.dumps(found)
    assert_no_apply(client, item, found)


BAD_GOOGLE = [{'items': [{'id': 'valid_id'}]},
    {'items': [{'id': 'valid_id', 'volumeInfo': {'title': 'x', 'industryIdentifiers': 42}}]},
    {'items': [None]}, {'items': {}}, {'items': [{'id': 'valid_id', 'volumeInfo': {
        'title': 'x', 'industryIdentifiers': [{'type': [], 'identifier': ISBN}]}}]}]


# Every malformed shape falls back the same way once CatalogError is raised; one of
# them also checks a successful photo fallback.
@pytest.mark.parametrize('raw,photo_succeeds', [(raw, False) for raw in BAD_GOOGLE] + [(BAD_GOOGLE[0], True)])
def test_google_malformed_preserves_error_and_continues_fallback(app, client, location, monkeypatch, raw, photo_succeeds):
    calls = []
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'mock-only')
    def fetch(url, *, headers=None):
        calls.append(url)
        return {} if 'openlibrary' in url else raw
    monkeypatch.setattr(book_lookup, 'fetch_json', fetch)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: photo_doc() if photo_succeeds else {'parameters': {}})
    item = book(client, location)
    found = lookup(client, item).json
    assert len(calls) == 2
    assert [a['status'] for a in found['attempts']] == ['not_found', 'invalid_response', 'found' if photo_succeeds else 'not_found']
    if photo_succeeds:
        assert found['status'] == 'ready' and found['candidates'][0]['provider'] == '照片识别'
        assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0
    else:
        assert_no_apply(client, item, found)


# A response without items ({}) is also not_found: the malformed-photo and deadline
# tests' Google mock returns it.
@pytest.mark.parametrize('response,status', [({'items': []}, 'not_found'),
    (gb_data('9780306406157'), 'isbn_mismatch')])
def test_google_valid_nonmatching_and_zero_results_differ(app, client, location, monkeypatch, response, status):
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'mock-only')
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: {} if 'openlibrary' in url else response)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: {'parameters': {}})
    found = lookup(client, book(client, location)).json
    assert found['attempts'][1]['status'] == status
    assert found['attempts'][2]['status'] == 'not_found'


def test_google_partial_corruption_retains_valid_matches_and_error(app, client, location, monkeypatch):
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'mock-only')
    response = gb_data()
    response['items'].append({'id': 'broken'})
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: {} if 'openlibrary' in url else response)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: pytest.fail('valid Google result should stop fallback'))
    found = lookup(client, book(client, location)).json
    assert found['status'] == 'ready' and len(found['candidates']) == 1
    assert found['attempts'][1]['status'] == 'invalid_response'


def mock_http(monkeypatch, handler):
    monkeypatch.setattr(book_lookup, 'catalog_client', lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False))


@pytest.mark.parametrize('google_succeeds', [True, False])
def test_deep_json_is_invalid_response_then_continues(app, client, location, monkeypatch, google_succeeds):
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'mock-only')
    calls = []
    def handler(request):
        calls.append(request.url.host)
        if request.url.host == 'openlibrary.org':
            return httpx.Response(200, content=b'{"nested":' + b'[' * 2000 + b'0' + b']' * 2000 + b'}')
        return httpx.Response(200, json=gb_data() if google_succeeds else {})
    mock_http(monkeypatch, handler)
    original_loads = json.loads
    def bounded_parser(raw, *args, **kwargs):
        # Parser recursion thresholds differ by Python version; reproduce its failure deterministically.
        if isinstance(raw, (bytes, bytearray)) and raw.startswith(b'{"nested":'):
            raise RecursionError('provider secret')
        return original_loads(raw, *args, **kwargs)
    monkeypatch.setattr(book_lookup.json, 'loads', bounded_parser)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: {'parameters': {}})
    item = book(client, location)
    found = lookup(client, item).json
    assert calls == ['openlibrary.org', 'www.googleapis.com']
    assert found['attempts'][0]['status'] == 'invalid_response'
    if google_succeeds:
        assert found['status'] == 'ready'
    else:
        assert_no_apply(client, item, found)


def test_request_total_deadline_closes_trickling_response_and_falls_back(app, client, location, monkeypatch):
    class SlowBody(httpx.AsyncByteStream):
        closed = False
        async def __aiter__(self):
            for _ in range(1000):
                await anyio.sleep(.005)  # Every chunk arrives well within a socket timeout.
                yield b' '
        async def aclose(self):
            self.closed = True
    body = SlowBody()
    monkeypatch.setattr(book_lookup, 'CATALOG_DEADLINE', .03)
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'mock-only')
    calls = []
    def handler(request):
        calls.append(request.url.host)
        return (httpx.Response(200, stream=body) if len(calls) == 1 else httpx.Response(200, json={}))
    mock_http(monkeypatch, handler)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: {'parameters': {}})
    item = book(client, location)
    found = lookup(client, item).json
    assert body.closed
    assert [a['status'] for a in found['attempts']] == ['deadline_exceeded', 'not_found', 'not_found']
    assert calls == ['openlibrary.org', 'www.googleapis.com']
    assert_no_apply(client, item, found)


def test_total_deadline_also_covers_waiting_for_headers(monkeypatch):
    async def handler(request):
        await anyio.sleep(1)
        return httpx.Response(200, json={})
    mock_http(monkeypatch, handler)
    monkeypatch.setattr(book_lookup, 'CATALOG_DEADLINE', .02)
    with pytest.raises(book_lookup.CatalogError) as exc:
        book_lookup.fetch_json('https://openlibrary.org/api/books')
    assert exc.value.code == 'deadline_exceeded'


def test_redirect_is_not_followed(monkeypatch):
    calls = []
    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(302, headers={'location': 'http://127.0.0.1:8765'})
    mock_http(monkeypatch, handler)
    with pytest.raises(book_lookup.CatalogError) as exc:
        book_lookup.fetch_json('https://openlibrary.org/api/books')
    assert exc.value.code == 'http_error' and calls == ['openlibrary.org']


def test_catalog_client_enables_environment_proxy(monkeypatch):
    seen = {}
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: seen.update(kwargs))
    REAL_CATALOG_CLIENT()
    assert seen['trust_env'] is True and seen['follow_redirects'] is False


def test_cached_lookup_does_not_wait_for_other_network_request(monkeypatch):
    catalog = book_lookup.BookCatalog()
    entered, release = threading.Event(), threading.Event()
    def fetch(url, *, headers=None):
        if '9780306406157' in url:
            entered.set()
            assert release.wait(2)
            return ol_data('9780306406157')
        return ol_data()
    monkeypatch.setattr(book_lookup, 'fetch_json', fetch)
    expected = catalog.lookup(ISBN)
    catalog.last_open_library = 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(catalog.lookup, '9780306406157')
        try:
            assert entered.wait(1)
            assert pool.submit(catalog.lookup, ISBN).result(timeout=.5) == expected
        finally:
            release.set()
        assert slow.result()[0]


def test_unicode_isbn_in_photo_matches_input(app, client, location, monkeypatch):
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: {})
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: photo_doc(isbn=fact('ＩＳＢＮ：９７８‐７–１１１‐６３６１５–１')))
    found = lookup(client, book(client, location), 'ISBN-13: 9787111636151').json
    assert found['status'] == 'ready' and found['candidates'][0]['document']['parameters']['isbn']['value'] == ISBN


def test_failed_lookup_retention_keeps_newest_twenty_without_altering_attributes(app, client, location):
    item = book(client, location)
    results = []
    with app.app_context():
        ctx = Context(app.db())
        for _ in range(INACTIVE_LOOKUPS_PER_BOOK + 2):
            results.append(apply(ctx, SaveBookLookup({'operation_id': uid(), 'isbn': ISBN,
                'item_version': 1, 'attribute_version': 0,
                'result': {'status': 'not_found', 'candidates': [], 'attempts': []}}, target=item['id'])))
        command = SaveBookLookup({'operation_id': uid(), 'isbn': ISBN, 'item_version': 1, 'attribute_version': 0,
            'result': {'status': 'not_found', 'candidates': [], 'attempts': []}}, target=item['id'])
        apply(ctx, command)
        assert apply(ctx, command).replayed
        assert app.db().execute('SELECT COUNT(*) FROM book_lookups').fetchone()[0] == INACTIVE_LOOKUPS_PER_BOOK
        assert app.db().execute('SELECT COUNT(*) FROM item_attributes').fetchone()[0] == 0
    assert client.get(f'/api/items/{item["id"]}/book-lookup/{results[0]["id"]}').status_code == 404
    assert client.get(f'/api/items/{item["id"]}/book-lookup/{results[-1]["id"]}').status_code == 200


def test_ready_candidate_survives_failed_retries_and_can_still_be_confirmed(app, client, location, monkeypatch):
    # Past the limit; exactly at the limit is the retention test above.
    retries = 22
    item = book(client, location)
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    ready = lookup(client, item).json
    assert ready['status'] == 'ready'
    with app.app_context():
        ctx = Context(app.db())
        for index in range(retries):
            apply(ctx, SaveBookLookup({'operation_id': uid(), 'isbn': ISBN,
                'item_version': 1, 'attribute_version': 0,
                'result': {'status': 'unavailable' if index % 2 else 'not_found',
                           'candidates': [], 'attempts': []}}, target=item['id']))
        assert app.db().execute('SELECT COUNT(*) FROM book_lookups').fetchone()[0] == 21
    assert client.get(f'/api/items/{item["id"]}/book-lookup/{ready["id"]}').json == ready
    assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0
    accepted = client.post(f'/api/items/{item["id"]}/book-lookup/apply', headers=H, json=acceptance(ready))
    assert accepted.status_code == 200
    assert accepted.json['version'] == 1
    assert accepted.json['document'] == ready['candidates'][0]['document']


@pytest.mark.parametrize('edit', ['item', 'attributes'])
def test_stale_ready_retention_preserves_all_current_candidates_and_other_books(
        app, client, location, monkeypatch, edit):
    distinct_catalog_results(monkeypatch)
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    # Equal timestamps must retain the newest inserted inactive rows deterministically.
    monkeypatch.setattr('inventory.items.books.now', lambda: '2026-10-10T00:00:00+00:00')
    item, other = book(client, location), book(client, location)
    other_candidate = lookup(client, other).json
    old = [lookup(client, item).json for _ in range(INACTIVE_LOOKUPS_PER_BOOK + 3)]
    assert all(result['status'] == 'ready' for result in old)
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM book_lookups WHERE item_id=?',
                                (item['id'],)).fetchone()[0] == len(old)
    if edit == 'item':
        changed = client.put('/api/items/' + item['id'], headers=H, json={
            **item, 'operation_id': uid(), 'version': item['version'], 'reason': '改名', 'name': '新书名'})
    else:
        changed = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
            'operation_id': uid(), 'version': 0, 'reason': '核对版次',
            'document': {'capabilities': [], 'parameters': {'edition': fact('第1版', 'user', 'confirmed')}}})
    assert changed.status_code == 200
    current = [lookup(client, item).json for _ in range(INACTIVE_LOOKUPS_PER_BOOK + 3)]
    with app.app_context():
        ids = {row[0] for row in app.db().execute('SELECT id FROM book_lookups WHERE item_id=?', (item['id'],))}
        assert ids == {result['id'] for result in old[-INACTIVE_LOOKUPS_PER_BOOK:] + current}
    assert client.get(f'/api/items/{item["id"]}/book-lookup/{old[0]["id"]}').status_code == 404
    assert client.get(f'/api/items/{other["id"]}/book-lookup/{other_candidate["id"]}').json == other_candidate
    # Even the oldest still-current candidate survives repeated cache hits and can be applied.
    assert client.get(f'/api/items/{item["id"]}/book-lookup/{current[0]["id"]}').json == current[0]
    accepted = client.post(f'/api/items/{item["id"]}/book-lookup/apply', headers=H, json=acceptance(current[0]))
    assert accepted.status_code == 200
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM book_lookups WHERE item_id=?',
                                (item['id'],)).fetchone()[0] == INACTIVE_LOOKUPS_PER_BOOK


def test_applied_ready_lookups_are_bounded_and_pruned_receipts_still_replay(app, client, location, monkeypatch):
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    item = book(client, location)
    route = f'/api/items/{item["id"]}/book-lookup/apply'
    accepted = []
    for index in range(INACTIVE_LOOKUPS_PER_BOOK + 3):
        candidate = lookup(client, item).json
        request = acceptance(candidate)
        saved = client.post(route, headers=H, json=request)
        assert saved.status_code == 200 and saved.json['version'] == index + 1
        accepted.append((candidate, request, saved.json))
        with app.app_context():
            assert app.db().execute('SELECT COUNT(*) FROM book_lookups WHERE item_id=?',
                                    (item['id'],)).fetchone()[0] == min(index + 1, INACTIVE_LOOKUPS_PER_BOOK)
    first, request, result = accepted[0]
    assert client.get(f'/api/items/{item["id"]}/book-lookup/{first["id"]}').status_code == 404
    replay = client.post(route, headers=H, json=request)
    assert replay.status_code == 200 and replay.json == result
    assert replay.headers['X-Inventory-Replayed'] == 'true'
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM attribute_history WHERE item_id=?',
                                (item['id'],)).fetchone()[0] == len(accepted)
    latest_result = accepted[-1][2]
    undone = client.post(f'/api/agent/items/{item["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'reason': '撤销最后确认', 'version': latest_result['version'],
        'history_id': latest_result['history_id']})
    assert undone.status_code == 200


def test_ready_cleanup_rolls_back_with_failed_confirmation(app, client, location, monkeypatch):
    import inventory.items.books as books
    distinct_catalog_results(monkeypatch)
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    item = book(client, location)
    candidates = [lookup(client, item).json for _ in range(INACTIVE_LOOKUPS_PER_BOOK + 3)]
    prune = books._prune_lookups
    def fail_after_cleanup(*args):
        prune(*args)
        raise RuntimeError('failure after cleanup')
    monkeypatch.setattr(books, '_prune_lookups', fail_after_cleanup)
    request = acceptance(candidates[0])
    with app.app_context():
        with pytest.raises(RuntimeError, match='failure after cleanup'):
            apply(Context(app.db()), ApplyBookCandidate(request, target=item['id']))
        assert app.db().execute('SELECT COUNT(*) FROM book_lookups').fetchone()[0] == len(candidates)
        assert app.db().execute('SELECT COUNT(*) FROM item_attributes').fetchone()[0] == 0
        assert app.db().execute('SELECT COUNT(*) FROM attribute_history').fetchone()[0] == 0
        assert app.db().execute('SELECT 1 FROM operations WHERE id=?', (request['operation_id'],)).fetchone() is None


def test_repeated_ready_lookup_reuses_result_and_remains_applicable(app, client, location, monkeypatch):
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    item = book(client, location)
    first = lookup(client, item).json
    for _ in range(3):
        assert lookup(client, item).json == first
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM book_lookups').fetchone()[0] == 1
    result = client.post(f'/api/items/{item["id"]}/book-lookup/apply', headers=H, json=acceptance(first))
    assert result.status_code == 200
    next_version = lookup(client, item).json
    assert next_version['id'] != first['id'] and next_version['attribute_version'] == 1


@pytest.mark.parametrize('level', [logging.INFO, logging.DEBUG])
@pytest.mark.parametrize('mode', ['success', 'http_error', 'proxy_success', 'proxy_http_error', 'proxy_error'])
def test_google_key_never_enters_httpx_or_httpcore_logs(monkeypatch, caplog, level, mode):
    # Exercise real HTTPX/httpcore logging and environment proxy selection, replacing
    # only socket I/O. A mocked HTTPX transport would skip httpcore DEBUG logs.
    from httpcore import AsyncMockStream
    from httpcore._backends.auto import AutoBackend
    key = 'PR44_FAKE_KEY_HEADER_REGRESSION'
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', key)
    proxy = mode.startswith('proxy_')
    if proxy:
        monkeypatch.setenv('HTTPS_PROXY', 'http://proxy-user:fake-proxy-password@proxy.example:8080')
    payload = json.dumps(gb_data()).encode()
    status = b'403 Forbidden' if mode.endswith('http_error') else b'200 OK'
    buffers = [b'HTTP/1.1 ' + status + b'\r\nContent-Length: ' + str(len(payload)).encode() + b'\r\n\r\n' + payload]
    if proxy:
        buffers.insert(0, b'HTTP/1.1 200 Connection Established\r\n\r\n')
    if mode == 'proxy_error':
        buffers = [b'HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n']
    sent, connections = [], []
    class RecordingStream(AsyncMockStream):
        async def write(self, buffer, timeout=None):
            sent.append(buffer)
    async def connect(self, host, port, **kwargs):
        connections.append((host, port))
        return RecordingStream(list(buffers))
    monkeypatch.setattr(AutoBackend, 'connect_tcp', connect)
    monkeypatch.setattr(book_lookup, 'catalog_client', REAL_CATALOG_CLIENT)
    with caplog.at_level(level):
        if mode.endswith('error'):
            with pytest.raises(book_lookup.CatalogError) as error:
                book_lookup.BookCatalog().google_books(ISBN)
            assert error.value.code == ('network_error' if mode == 'proxy_error' else 'http_error')
            assert key not in str(error.value)
        else:
            assert book_lookup.BookCatalog().google_books(ISBN)[0]['provider'] == 'Google Books'
    assert connections == [('proxy.example', 8080) if proxy else ('www.googleapis.com', 443)]
    if mode != 'proxy_error':
        assert any(b'x-goog-api-key: ' + key.lower().encode() in part.lower() for part in sent)
        assert any(record.name == 'httpx' and 'HTTP Request' in record.getMessage() for record in caplog.records)
    assert all(key.encode() not in part.split(b'\r\n', 1)[0] for part in sent)
    if level == logging.DEBUG:
        assert any(record.name.startswith('httpcore.') for record in caplog.records)
    assert key not in caplog.text and 'fake-proxy-password' not in caplog.text


def test_missing_socks_dependency_is_network_error_and_continues_to_photo(app, client, location, monkeypatch):
    monkeypatch.setenv('ALL_PROXY', 'socks5://proxy.example:1080')
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'fake-only')
    monkeypatch.setitem(sys.modules, 'socksio', None)
    monkeypatch.setattr(book_lookup, 'catalog_client', REAL_CATALOG_CLIENT)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: photo_doc())
    found = lookup(client, book(client, location)).json
    assert found['status'] == 'ready'
    assert [attempt['status'] for attempt in found['attempts']] == ['network_error', 'network_error', 'found']
    assert 'fake-only' not in json.dumps(found)
