"""Book catalog adapters and HTTP entry points. No inventory writes outside apply."""
import copy
import json
import os
import re
import threading
import time
import urllib.request
import uuid
from collections import OrderedDict
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl

from flask import jsonify
from attributes import accept_extraction, schema_for
from inventory.errors import DomainError
from inventory.items.books import BOOK_CATEGORY, ApplyBookCandidate, SaveBookLookup, book_snapshot, get_book_lookup
from inventory.items.isbn import normalize_isbn
from inventory.migrations.book_lookup import migrate
from inventory.operations import apply
from operation_http import context, response

MAX_RESPONSE = 2 * 1024 * 1024


class CatalogError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_json(url):
    request = urllib.request.Request(url, headers={
        'User-Agent': 'YouwuInventory/1.0 (https://github.com/kun-g/personal_inventory)',
        'Accept': 'application/json'})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=12) as reply:
            raw = reply.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError('oversized')
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError('not an object')
        return result
    except HTTPError as exc:
        code = exc.code
        exc.close()
        raise CatalogError('http_error', f'书目服务返回 HTTP {code}，可稍后重新查询') from None
    except (OSError, HTTPException):
        raise CatalogError('network_error', '书目服务连接失败或超时，可稍后重新查询') from None
    except (ValueError, UnicodeError):
        raise CatalogError('invalid_response', '书目服务返回了无效或过大的响应') from None


def safe_url(value, hosts):
    if not isinstance(value, str):
        return ''
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ('http', 'https') or parsed.hostname not in hosts
                or parsed.username or parsed.password or parsed.port not in (None, 80, 443)):
            return ''
        # Keep only public cover parameters; never echo API keys/provider credentials.
        query = urlencode([(key, val) for key, val in parse_qsl(parsed.query)
                           if key in ('id', 'printsec', 'img', 'zoom', 'edge', 'w')])
        return urlunsplit(('https', parsed.hostname, parsed.path, query, ''))
    except ValueError:
        return ''


def matching_isbn(values, isbn):
    if not isinstance(values, list):
        return False
    for value in values:
        try:
            if normalize_isbn(value) == isbn:
                return True
        except ValueError:
            pass
    return False


def catalog_candidate(isbn, values, provider, source_url, cover_url=''):
    schema = schema_for(BOOK_CATEGORY)
    parameters, warnings = {}, []
    for key, value in {**values, 'isbn': isbn}.items():
        if key not in schema['parameters'] or not isinstance(value, str) or not value.strip():
            continue
        if len(value.strip()) > 120:
            warnings.append(schema['parameters'][key]['label'] + '超过属性长度限制，请人工核对')
            continue
        parameters[key] = {'value': value.strip(), 'source': 'datasheet', 'confidence': 'unverified',
                           'evidence': f'{provider} · ISBN {isbn} · {source_url}'[:300]}
    return {'provider': provider, 'source_url': source_url, 'cover_url': cover_url,
            'document': {'capabilities': [], 'parameters': parameters},
            'warnings': warnings + ['请核对书名、作者和版次；书目收录不等于实物已确认']}


def named_list(value):
    if not isinstance(value, list):
        return ''
    return '、'.join(entry['name'].strip() for entry in value
                    if isinstance(entry, dict) and isinstance(entry.get('name'), str) and entry['name'].strip())


def publication_year(value):
    years = re.findall(r'(?<![0-9])(?:1[0-9]{3}|20[0-9]{2})(?![0-9])', value if isinstance(value, str) else '')
    return years[0] if len(set(years)) == 1 else ''


class BookCatalog:
    """Small per-process ISBN cache and Open Library's one-request/second pacing."""
    def __init__(self):
        self.cache = OrderedDict()
        self.lock = threading.Lock()
        self.last_open_library = 0.0

    def open_library(self, isbn):
        # Serialize only rate pacing/network for this public catalog, never SQLite.
        with self.lock:
            delay = self.last_open_library + 1 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self.last_open_library = time.monotonic()
            data = fetch_json('https://openlibrary.org/api/books?' + urlencode({
                'bibkeys': 'ISBN:' + isbn, 'jscmd': 'data', 'format': 'json'}))
        book = data.get('ISBN:' + isbn)
        if book is None:
            return []
        if not isinstance(book, dict) or not isinstance(book.get('title'), str) or not book['title'].strip():
            raise CatalogError('invalid_response', 'Open Library 书目格式无效')
        identifiers = book.get('identifiers', {})
        if isinstance(identifiers, dict):
            reported = (identifiers.get('isbn_13') or []) + (identifiers.get('isbn_10') or [])
            if reported and not matching_isbn(reported, isbn):
                raise CatalogError('isbn_mismatch', 'Open Library 返回的 ISBN 与查询不一致')
        cover = book.get('cover') if isinstance(book.get('cover'), dict) else {}
        return [catalog_candidate(isbn, {
            'title': book['title'], 'author': named_list(book.get('authors')),
            'publisher': named_list(book.get('publishers')), 'published_year': publication_year(book.get('publish_date')),
        }, 'Open Library', 'https://openlibrary.org/isbn/' + isbn,
            safe_url(cover.get('medium') or cover.get('large'), {'covers.openlibrary.org'}))]

    def google_books(self, isbn):
        key = os.environ.get('INVENTORY_GOOGLE_BOOKS_API_KEY', '').strip()
        if not key or key.startswith('op://'):
            raise CatalogError('missing_key', '未配置 INVENTORY_GOOGLE_BOOKS_API_KEY，请通过 op run 注入后重试')
        data = fetch_json('https://www.googleapis.com/books/v1/volumes?' + urlencode({
            'q': 'isbn:' + isbn, 'key': key, 'maxResults': 5}))
        entries = data.get('items', [])
        if not isinstance(entries, list):
            raise CatalogError('invalid_response', 'Google Books 书目格式无效')
        result = []
        for entry in entries:
            if not isinstance(entry, dict) or not re.fullmatch(r'[A-Za-z0-9_-]+', str(entry.get('id', ''))):
                continue
            book = entry.get('volumeInfo')
            if not isinstance(book, dict) or not isinstance(book.get('title'), str) or not book['title'].strip():
                continue
            identifiers = book.get('industryIdentifiers', [])
            if not isinstance(identifiers, list) or not matching_isbn([
                    pair.get('identifier') for pair in identifiers if isinstance(pair, dict)
                    and pair.get('type') in ('ISBN_10', 'ISBN_13')], isbn):
                continue
            authors = book.get('authors')
            cover = book.get('imageLinks') if isinstance(book.get('imageLinks'), dict) else {}
            result.append(catalog_candidate(isbn, {
                'title': book['title'], 'author': '、'.join(a for a in authors if isinstance(a, str)) if isinstance(authors, list) else '',
                'publisher': book.get('publisher'), 'published_year': publication_year(book.get('publishedDate')),
            }, 'Google Books', 'https://books.google.com/books?id=' + entry['id'],
                safe_url(cover.get('thumbnail'), {'books.google.com', 'books.googleusercontent.com'})))
        return result

    def lookup(self, isbn):
        with self.lock:
            cached = self.cache.get(isbn)
            if cached and time.monotonic() - cached[0] < 600:
                self.cache.move_to_end(isbn)
                return copy.deepcopy(cached[1])
        attempts = []
        for provider, query in [('Open Library', self.open_library), ('Google Books', self.google_books)]:
            try:
                candidates = query(isbn)
                attempts.append({'provider': provider, 'status': 'found' if candidates else 'not_found',
                                 'message': '已找到书目候选' if candidates else '没有匹配此 ISBN 的书目'})
            except CatalogError as exc:
                attempts.append({'provider': provider, 'status': exc.code, 'message': exc.message})
                continue
            except (TypeError, KeyError, ValueError):
                attempts.append({'provider': provider, 'status': 'invalid_response', 'message': '书目响应格式无效'})
                continue
            if candidates:
                result = (candidates, attempts)
                with self.lock:
                    self.cache[isbn] = (time.monotonic(), copy.deepcopy(result))
                    self.cache.move_to_end(isbn)
                    while len(self.cache) > 128:
                        self.cache.popitem(last=False)
                return result
        return [], attempts


def photo_candidate(app, snapshot, isbn):
    from recognition import extract_attributes, recognition_error
    photos = json.loads(snapshot['photos'])
    if not photos:
        raise CatalogError('no_photos', '没有实拍照片，请补拍封面和版权页后重新查询')
    paths = []
    for photo in photos:
        if app.photo_origin(photo) != 'user':
            continue
        path = app.config['DATA_DIR'] / 'photos' / photo
        if not path.is_file():
            raise CatalogError('photos_not_ready', '照片预览尚未就绪，请处理或重试预览后重新查询')
        paths.append(path)
    if not paths:
        raise CatalogError('no_photos', '请补拍实物封面和版权页后重新查询')
    try:
        raw = app.config.get('BOOK_ATTRIBUTE_EXTRACTOR', extract_attributes)(paths, BOOK_CATEGORY)
    except Exception as exc:
        raise CatalogError('vision_error', recognition_error(exc)) from None
    document = accept_extraction(BOOK_CATEGORY, raw)
    # Only actual photo facts are accepted; note/narration cannot be invented by vision.
    document['parameters'] = {key: fact for key, fact in document['parameters'].items() if fact['source'] == 'photo'}
    facts = document['parameters']
    if not facts:
        return []
    warning = []
    if 'isbn' in facts:
        try:
            detected = normalize_isbn(facts['isbn']['value'])
        except ValueError:
            raise CatalogError('photo_isbn_invalid', '照片中的 ISBN 校验失败，请核对或补拍版权页') from None
        if detected != isbn:
            raise CatalogError('isbn_mismatch', '照片中的 ISBN 与查询不一致，请核对实物后重新查询')
        facts['isbn']['value'] = detected
    else:
        facts['isbn'] = {'value': isbn, 'source': 'note', 'confidence': 'read', 'evidence': '查询时提供的 ISBN：' + isbn}
        warning.append('照片未读到 ISBN，请将输入号码与实物版权页核对')
    return [{'provider': '照片识别', 'source_url': '', 'cover_url': '', 'document': document,
             'warnings': warning + ['照片识别结果需人工核对，未读到的字段保持空缺']}]


def install(app, body):
    with app.app_context():
        migrate(app.db())
    catalog = BookCatalog()

    @app.post('/api/items/<item_id>/book-lookup')
    def lookup_book(item_id):
        supplied = body()
        try:
            isbn = normalize_isbn(supplied.get('isbn'))
        except ValueError as exc:
            raise DomainError('invalid_isbn', str(exc)) from None
        snapshot = book_snapshot(app.db(), item_id)
        candidates, attempts = catalog.lookup(isbn)
        if not candidates:
            try:
                candidates = photo_candidate(app, snapshot, isbn)
                attempts.append({'provider': '照片识别', 'status': 'found' if candidates else 'not_found',
                                 'message': '已提取照片候选' if candidates else '照片没有可读书目信息，请补拍封面和版权页'})
            except CatalogError as exc:
                attempts.append({'provider': '照片识别', 'status': exc.code, 'message': exc.message})
        status = 'ready' if candidates else ('unavailable' if any(
            attempt['status'] not in ('not_found', 'no_photos') for attempt in attempts) else 'not_found')
        result = {'status': status, 'candidates': candidates, 'attempts': attempts,
                  'message': '请核对候选并选择要写入的属性' if candidates else '未得到可用候选，请查看各来源结果后补拍或重新查询'}
        return response(apply(context(), SaveBookLookup({
            'operation_id': str(uuid.uuid4()), 'isbn': isbn, 'item_version': snapshot['version'],
            'attribute_version': snapshot['attribute_version'], 'result': result}, target=item_id)))

    @app.get('/api/items/<item_id>/book-lookup/<lookup_id>')
    def read_book_lookup(item_id, lookup_id):
        return jsonify(get_book_lookup(app.db(), item_id, lookup_id))

    @app.post('/api/items/<item_id>/book-lookup/apply')
    def apply_book_lookup(item_id):
        return response(apply(context(), ApplyBookCandidate(body(), target=item_id)))
