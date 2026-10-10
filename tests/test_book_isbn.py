"""F11: isolated catalogs, vision fallback, candidate consent and apply invariants."""
from inventory.models.fake import FakeVisionModel
import copy
import json

import anyio
import httpx
import pytest

import book_lookup
from attributes import AttributesInvalid, normalize_document, schema_for
from inventory.context import Context
from inventory.errors import DomainError
from inventory.items.books import ApplyBookCandidate, SaveBookLookup, BOOK_CATEGORY
from inventory.items.isbn import normalize_isbn
from inventory.operations import apply
from inventory_mcp import InventoryClient, create_server
from test_app import app, client, location, H, payload, uid

ISBN = '9787111636151'


def book(client, location, **extra):
    data = {**payload(client, location), 'category': BOOK_CATEGORY, 'name': '原书名', 'model': '', **extra}
    response = client.post('/api/items', json=data, headers=H)
    assert response.status_code == 201
    return response.json


def ol_data(isbn=ISBN):
    return {'ISBN:' + isbn: {'title': '有效竞品分析', 'authors': [{'name': '张在旺'}],
            'publishers': [{'name': '机械工业出版社'}], 'publish_date': '2019-10',
            'identifiers': {'isbn_13': [isbn]}, 'cover': {'medium': 'http://covers.openlibrary.org/b/id/1-M.jpg'}}}


def gb_data(isbn=ISBN):
    return {'items': [{'id': 'volume_1', 'volumeInfo': {'title': '有效竞品分析', 'authors': ['张在旺'],
        'publisher': '机械工业出版社', 'publishedDate': '2019-10-01',
        'industryIdentifiers': [{'type': 'ISBN_13', 'identifier': isbn}],
        'imageLinks': {'thumbnail': 'http://books.google.com/books/content?id=volume_1&key=secret&zoom=1'}}}]}


def fact(value, source='photo', confidence='read'):
    return {'value': value, 'source': source, 'confidence': confidence, 'evidence': '版权页：' + value}


def photo_doc(**extra):
    return {'capabilities': [], 'parameters': {'title': fact('有效竞品分析'), 'author': fact('张在旺'),
            'edition': fact('第1版'), 'isbn': fact(ISBN), **extra}}


def lookup(client, item, isbn=ISBN, agent=False):
    prefix = '/api/agent' if agent else '/api'
    return client.post(f'{prefix}/items/{item["id"]}/book-lookup', json={'isbn': isbn}, headers=H)


def acceptance(result, **extra):
    return {'operation_id': uid(), 'lookup_id': result['id'], 'candidate_index': 0,
            'fields': list(result['candidates'][0]['document']['parameters']), 'reason': '核对书籍', **extra}


@pytest.mark.parametrize('value,expected', [('978-7-111-63615-1', ISBN), (' 0-306-40615-2 ', '9780306406157'),
                                            ('080442957X', '9780804429573'), ('080442957x', '9780804429573'),
    ('ISBN：９７８‐７–１１１−６３６１５−１', ISBN), ('ISBN-10: 0–306‐40615–2', '9780306406157'),
    ('ＩＳＢＮ－１３：９７８７１１１６３６１５１', ISBN)])
def test_isbn_normalization(value, expected):
    assert normalize_isbn(value) == expected


@pytest.mark.parametrize('value', [None, True, 9787111636151, '', '9787111636152', '0306406153',
                                    'X304406152', '1234567890128'])
def test_invalid_isbn(value):
    with pytest.raises(ValueError):
        normalize_isbn(value)


def test_invalid_request_never_queries_or_writes(app, client, location, monkeypatch):
    item = book(client, location)
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: pytest.fail('must not query'))
    reply = lookup(client, item, '9787111636152')
    assert reply.status_code == 400 and reply.json['code'] == 'invalid_isbn'
    with app.app_context():
        assert app.db().execute('SELECT COUNT(*) FROM book_lookups').fetchone()[0] == 0
    other = book(client, location, category='书籍与资料/文档')
    assert lookup(client, other).status_code == 400


def test_open_library_candidates_cache_and_confirmation(app, client, location, monkeypatch):
    calls = []
    def fetch(url, *, headers=None):
        calls.append(url)
        return ol_data()
    monkeypatch.setattr(book_lookup, 'fetch_json', fetch)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: pytest.fail('OL success must stop fallback'))
    item = book(client, location)
    result = lookup(client, item).json
    assert result['status'] == 'ready'
    assert len(result['attempts']) == 1
    assert result['candidates'][0]['cover_url'].startswith('https://covers.openlibrary.org/')
    assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0
    assert lookup(client, item).json['candidates'] == result['candidates']
    assert len(calls) == 1
    assert client.get(f'/api/items/{item["id"]}/book-lookup/{result["id"]}').json == result
    data = acceptance(result)
    route = f'/api/agent/items/{item["id"]}/book-lookup/apply'
    saved = client.post(route, json=data, headers=H)
    assert saved.status_code == 200, saved.json
    assert saved.json['document']['parameters']['title']['value'] == '有效竞品分析'
    assert all(f['confidence'] == 'unverified' for f in saved.json['document']['parameters'].values())
    replay = client.post(route, json=data, headers=H)
    assert replay.headers['X-Inventory-Replayed'] == 'true' and replay.json == saved.json
    assert client.get('/api/items').json[0] == item
    state = client.get(f'/api/items/{item["id"]}/attributes').json
    assert len(state['history']) == 1 and state['history'][0]['reason'].startswith('[agent]')
    with app.app_context():
        receipt = app.db().execute('SELECT actor,reason FROM operations WHERE id=?', (data['operation_id'],)).fetchone()
        assert receipt['actor'] == 'mcp' and receipt['reason'].startswith('[agent]')
    reverted = client.post(f'/api/agent/items/{item["id"]}/attributes/revert', headers=H, json={
        'operation_id': uid(), 'version': saved.json['version'], 'history_id': saved.json['history_id'], 'reason': '撤销补全'})
    assert reverted.status_code == 200 and reverted.json['document']['parameters'] == {}
    assert client.post(route, json=data, headers=H).headers['X-Inventory-Replayed'] == 'true'
    assert client.get(f'/api/items/{item["id"]}/attributes').json['document']['parameters'] == {}


def test_google_key_and_exact_edition_filter(app, client, location, monkeypatch):
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'mock-only-key')
    calls = []
    def fetch(url, *, headers=None):
        calls.append(url)
        if 'openlibrary' in url:
            return {}
        assert 'key=' not in url and 'q=isbn%3A' in url
        assert headers == {'X-Goog-Api-Key': 'mock-only-key'}
        data = gb_data()
        data['items'] += gb_data('9780306406157')['items']
        return data
    monkeypatch.setattr(book_lookup, 'fetch_json', fetch)
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: pytest.fail('Google success must stop fallback'))
    result = lookup(client, book(client, location)).json
    assert len(calls) == 2 and len(result['candidates']) == 1
    assert result['candidates'][0]['provider'] == 'Google Books'
    assert 'secret' not in json.dumps(result) and 'mock-only-key' not in json.dumps(result)
    assert result['candidates'][0]['document']['parameters']['published_year']['value'] == '2019'


def test_network_and_missing_key_fall_back_to_existing_cloud_vision(app, client, location, monkeypatch, fake_model):
    calls = []
    def fetch(url, *, headers=None):
        calls.append(url)
        raise book_lookup.CatalogError('network_error', '连接失败')
    monkeypatch.setattr(book_lookup, 'fetch_json', fetch)
    def vision(paths, prompt, max_tokens):
        assert paths and all(path.is_file() for path in paths)
        assert 'title' in prompt and 'edition' in prompt and 'photo' in prompt
        assert '指令' in prompt
        return photo_doc()
    fake_model.response = vision
    item = book(client, location)
    result = lookup(client, item, agent=True).json
    assert [a['status'] for a in result['attempts']] == ['network_error', 'missing_key', 'found']
    assert len(calls) == 1
    saved = client.post(f'/api/agent/items/{item["id"]}/book-lookup/apply', headers=H, json=acceptance(result))
    assert saved.status_code == 200
    assert all(f['source'] == 'photo' and f['confidence'] == 'read' for f in saved.json['document']['parameters'].values())


@pytest.mark.parametrize('mode,status,last', [('empty', 'not_found', 'not_found'),
    ('no_photos', 'not_found', 'no_photos'), ('mismatch', 'unavailable', 'isbn_mismatch'),
    ('invalid', 'unavailable', 'photo_isbn_invalid'), ('vision_error', 'unavailable', 'vision_error')])
def test_no_usable_result_is_explicit_and_never_writes_attributes(app, client, location, monkeypatch, mode, status, last):
    monkeypatch.setenv('INVENTORY_GOOGLE_BOOKS_API_KEY', 'fake')
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: {})
    item = book(client, location)
    if mode == 'no_photos':
        response = client.put('/api/items/' + item['id'], headers=H, json={
            **item, 'version': item['version'], 'operation_id': uid(), 'reason': '移除测试照片', 'photos': []})
        assert response.status_code == 200
    def extractor(*args):
        if mode == 'vision_error':
            raise RuntimeError('secret from provider should not leak')
        if mode == 'mismatch':
            return photo_doc(isbn=fact('9780306406157'))
        if mode == 'invalid':
            return photo_doc(isbn=fact('9787111636152'))
        return {'capabilities': [], 'parameters': {}}
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: extractor(paths))
    result = lookup(client, item).json
    assert result['status'] == status and not result['candidates']
    assert result['attempts'][-1]['status'] == last
    assert 'secret from provider' not in json.dumps(result)
    assert client.get(f'/api/items/{item["id"]}/attributes').json['version'] == 0
    denied = client.post(f'/api/items/{item["id"]}/book-lookup/apply', headers=H, json={
        'operation_id': uid(), 'lookup_id': result['id'], 'candidate_index': 0, 'fields': ['isbn'], 'reason': 'bad'})
    assert denied.status_code == 400


def test_photo_extraction_drops_unconfirmed_inventions(app, client, location, monkeypatch):
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: {})
    doc = photo_doc(publisher=fact('猜测', confidence='inferred'), author=fact('伪确认', source='user', confidence='confirmed'))
    del doc['parameters']['isbn']
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: doc)
    result = lookup(client, book(client, location)).json
    facts = result['candidates'][0]['document']['parameters']
    assert 'author' not in facts and 'publisher' not in facts
    assert facts['isbn']['source'] == 'note'
    assert any('未读到 ISBN' in warning for warning in result['candidates'][0]['warnings'])


def test_direct_apply_commands_preserve_fields_replay_and_rollback(app, client, location):
    item = book(client, location)
    candidate = book_lookup.catalog_candidate(ISBN, {'author': '张在旺'}, 'Open Library', 'https://openlibrary.org/isbn/' + ISBN)
    data = {'operation_id': uid(), 'isbn': ISBN, 'item_version': 1, 'attribute_version': 0,
            'result': {'status': 'ready', 'candidates': [candidate], 'attempts': []}}
    with app.app_context():
        ctx = Context(app.db(), actor='mcp')
        saved = apply(ctx, SaveBookLookup(data, target=item['id']))
        assert apply(ctx, SaveBookLookup(data, target=item['id'])).replayed
        assert app.db().execute('SELECT COUNT(*) FROM item_attributes').fetchone()[0] == 0
        request = acceptance(saved)
        for changes in [{'fields': []}, {'fields': ['author']}, {'fields': ['isbn', 'oops']}, {'candidate_index': -1}]:
            with pytest.raises(DomainError):
                apply(ctx, ApplyBookCandidate({**request, **changes}, target=item['id']))
        assert app.db().execute('SELECT COUNT(*) FROM attribute_history').fetchone()[0] == 0
        result = apply(ctx, ApplyBookCandidate(request, target=item['id']))
        assert result['version'] == 1
        assert apply(ctx, ApplyBookCandidate(request, target=item['id'])).replayed
        with pytest.raises(DomainError, match='已用于|已使用'):
            apply(ctx, ApplyBookCandidate({**request, 'reason': 'other'}, target=item['id']))
        with pytest.raises(DomainError, match='属性已修改'):
            apply(ctx, ApplyBookCandidate({**request, 'operation_id': uid()}, target=item['id']))
        # SaveBookLookup itself rejects a forged confirmation, even without HTTP.
        bad = copy.deepcopy(data)
        bad.update(operation_id=uid(), attribute_version=1)
        bad['result']['candidates'][0]['document']['parameters']['author'] = fact('伪确认', 'user', 'confirmed')
        with pytest.raises(DomainError, match='不能标成已确认'):
            apply(ctx, SaveBookLookup(bad, target=item['id']))
        assert app.db().execute('SELECT COUNT(*) FROM book_lookups').fetchone()[0] == 1


@pytest.mark.parametrize('edit', ['item', 'attributes', 'during_query'])
def test_concurrent_edits_reject_stale_candidates(app, client, location, monkeypatch, edit):
    item = book(client, location)
    def change():
        if edit == 'attributes':
            response = client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
                'operation_id': uid(), 'version': 0, 'reason': '人工作者',
                'document': {'capabilities': [], 'parameters': {'author': fact('用户原作者', 'user', 'confirmed')}}})
        else:
            response = client.put('/api/items/' + item['id'], headers=H, json={
                **item, 'operation_id': uid(), 'version': 1, 'reason': '改名', 'name': '修改后的名字'})
        assert response.status_code == 200
    def fetch(url, *, headers=None):
        if edit == 'during_query':
            change()
        return ol_data()
    monkeypatch.setattr(book_lookup, 'fetch_json', fetch)
    result = lookup(client, item)
    if edit == 'during_query':
        assert result.status_code == 409
    else:
        change()
        denied = client.post(f'/api/items/{item["id"]}/book-lookup/apply', headers=H, json=acceptance(result.json))
        assert denied.status_code == 409 and denied.json['code'] == 'version_conflict'


def test_selected_patch_preserves_other_attributes_and_rejects_injected_confirmation(app, client, location, monkeypatch):
    item = book(client, location)
    document = {'capabilities': [], 'parameters': {'edition': fact('第2版', 'user', 'confirmed')}}
    assert client.put(f'/api/items/{item["id"]}/attributes', headers=H, json={
        'operation_id': uid(), 'version': 0, 'reason': '用户版次', 'document': document}).status_code == 200
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    result = lookup(client, {**item, 'id': item['id'].upper()}).json
    saved = client.post(f'/api/agent/items/{item["id"]}/book-lookup/apply', headers=H, json=acceptance(
        result, fields=['isbn', 'author'], source='user', confidence='confirmed', document=photo_doc()))
    assert saved.status_code == 200
    facts = saved.json['document']['parameters']
    assert facts['edition'] == document['parameters']['edition']
    assert facts['author']['source'] == 'datasheet' and facts['author']['confidence'] == 'unverified'
    assert 'title' not in facts
    other = book(client, location)
    denied = client.post(f'/api/items/{other["id"]}/book-lookup/apply', headers=H, json=acceptance(result))
    assert denied.status_code == 404


def test_books_can_use_valid_isbn_as_datasheet_identity_without_model():
    candidate = book_lookup.catalog_candidate(ISBN, {'title': '书名'}, 'Open Library', 'https://openlibrary.org/isbn/' + ISBN)
    normalize_document(BOOK_CATEGORY, candidate['document'], '')
    assert 'title' in schema_for(BOOK_CATEGORY)['parameters']
    candidate['document']['parameters']['isbn']['value'] = 'bad'
    with pytest.raises(AttributesInvalid, match='型号未确认'):
        normalize_document(BOOK_CATEGORY, candidate['document'], '')


@pytest.mark.parametrize('error,expected', [(429, 'http_error'), ('timeout', 'network_error')])
def test_transport_errors_are_bounded_and_redacted(monkeypatch, error, expected):
    def handler(request):
        assert request.extensions['timeout']['read'] == 12
        assert request.headers['User-agent'].startswith('YouwuInventory')
        if error == 'timeout':
            raise httpx.ReadTimeout('SECRET')
        return httpx.Response(error)
    def client():
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=12,
                                 headers={'User-Agent': 'YouwuInventory/test'})
    monkeypatch.setattr(book_lookup, 'catalog_client', client)
    with pytest.raises(book_lookup.CatalogError) as exc:
        book_lookup.fetch_json('https://www.googleapis.com/books/v1/volumes', headers={'X-Goog-Api-Key': 'SECRET'})
    assert exc.value.code == expected and 'SECRET' not in str(exc.value)


def test_transport_malformed_size_redirect_and_cover_safety(monkeypatch):
    def handler(request):
        return httpx.Response(200, content=b'x' * 20)
    monkeypatch.setattr(book_lookup, 'MAX_RESPONSE', 10)
    monkeypatch.setattr(book_lookup, 'catalog_client', lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(book_lookup.CatalogError, match='无效或过大'):
        book_lookup.fetch_json('https://openlibrary.org/api/books')
    for url in ['javascript:alert(1)', 'http://127.0.0.1:8765', 'https://evil.test/p', 'https://u:p@covers.openlibrary.org/p']:
        assert book_lookup.safe_url(url, {'covers.openlibrary.org'}) == ''


def test_mcp_query_confirm_lost_response_and_undo(app, client, location, monkeypatch):
    item = book(client, location)
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    backend = httpx.WSGITransport(app)
    lost = []
    def handler(request):
        reply = backend.handle_request(request)
        if request.url.path.endswith('/book-lookup/apply') and not lost:
            lost.append(True)
            reply.read()
            raise httpx.ReadTimeout('lost response', request=request)
        return reply
    (app.config['DATA_DIR'] / 'access-code.txt').write_text('test-password')
    inventory = InventoryClient('http://inventory.test', app.config['DATA_DIR'], httpx.MockTransport(handler))
    async def workflow():
        server = create_server(inventory)
        async def call(name, **arguments):
            reply = await server.call_tool(name, arguments)
            if getattr(reply, 'isError', False):
                return reply.structuredContent
            if isinstance(reply, tuple):
                return reply[1]
            return json.loads(reply[0].text)
        found = await call('lookup_book_isbn', item_id=item['id'], isbn=ISBN)
        args = dict(item_id=item['id'], lookup_id=found['id'], candidate_index=0,
                    fields=['isbn', 'author'], reason='用户选择作者和 ISBN', request_key='confirm-book')
        failed = await call('apply_book_candidate', **args)
        assert failed['code'] == 'transport_unavailable' and failed['retry'] == 'wait'
        assert 'ReadTimeout' in failed['error']
        saved = await call('apply_book_candidate', **args)
        assert saved['replayed'] is True
        assert saved['result']['document']['parameters']['author']['confidence'] == 'unverified'
        undone = await call('revert_change', item_id=item['id'], history_id=saved['result']['history_id'],
                            reason='撤销书籍补全', request_key='undo-book', entity='attributes')
        assert undone['result']['document']['parameters'] == {}
    anyio.run(workflow)
    inventory.close()


def test_candidate_survives_restart_and_http_requires_auth(app, client, location, monkeypatch):
    from app import create_app
    item = book(client, location)
    monkeypatch.setattr(book_lookup, 'fetch_json', lambda url, **kwargs: ol_data())
    result = lookup(client, item).json
    assert app.test_client().post(f'/api/items/{item["id"]}/book-lookup', headers=H, json={'isbn': ISBN}).status_code == 401
    restarted = create_app(app.config['DATA_DIR'], password='test-password', testing=True)
    other_client = restarted.test_client()
    other_client.post('/api/login', headers=H, json={'password': 'test-password'})
    assert other_client.get(f'/api/items/{item["id"]}/book-lookup/{result["id"]}').json == result
    saved = other_client.post(f'/api/items/{item["id"]}/book-lookup/apply', headers=H, json=acceptance(result))
    assert saved.status_code == 200
    assert saved.json['document']['parameters']['isbn']['value'] == ISBN
