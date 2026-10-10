"""Book catalog adapters and HTTP entry points. No inventory writes outside apply."""
import copy
import json
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
import anyio
import httpx
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl

from flask import jsonify
from inventory.items.attribute_schema import accept_extraction, schema_for
from inventory.errors import DomainError
from inventory.items.books import BOOK_CATEGORY, ApplyBookCandidate, SaveBookLookup, book_snapshot, get_book_lookup
from inventory.items.isbn import normalize_isbn
from inventory.operations import apply
from operation_http import context, response

MAX_RESPONSE = 2 * 1024 * 1024
CATALOG_DEADLINE = 20


class CatalogError(Exception):
    def __init__(self, code, message, *, candidates=None, model_error=None):
        self.code, self.message = code, message
        self.candidates = candidates or []
        self.model_error = model_error
        super().__init__(message)


def catalog_client():
    """Respect environment proxy configuration; credentials never enter results."""
    return httpx.AsyncClient(timeout=12, trust_env=True, follow_redirects=False, headers={
        'User-Agent': 'YouwuInventory/1.0 (https://github.com/kun-g/personal_inventory)',
        'Accept': 'application/json'})


async def fetch_json_async(url, headers=None):
    # Cancellation bounds headers + every body chunk together, including slow trickles.
    # No detached worker or unfinished response remains after a deadline.
    try:
        with anyio.fail_after(CATALOG_DEADLINE):
            async with catalog_client() as client:
                async with client.stream('GET', url, headers=headers) as reply:
                    reply.raise_for_status()
                    raw = bytearray()
                    async for chunk in reply.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > MAX_RESPONSE:
                            raise ValueError('oversized')
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ValueError('not an object')
                await anyio.lowlevel.checkpoint()
                return result
    except TimeoutError:
        raise CatalogError('deadline_exceeded', '书目请求超过总时限，请稍后重新查询') from None
    except httpx.HTTPStatusError as exc:
        raise CatalogError('http_error', f'书目服务返回 HTTP {exc.response.status_code}，可稍后重新查询') from None
    except (httpx.HTTPError, ImportError):
        raise CatalogError('network_error', '书目服务连接失败或超时，可稍后重新查询') from None
    except (ValueError, UnicodeError, RecursionError):
        raise CatalogError('invalid_response', '书目服务返回了无效或过大的响应') from None


def fetch_json(url, *, headers=None):
    return anyio.run(fetch_json_async, url, headers)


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
        self.cache_lock = threading.Lock()
        self.rate_lock = threading.Lock()
        self.last_open_library = 0.0

    def open_library(self, isbn):
        # Pace request starts; neither the network nor pacing holds the cache lock.
        with self.rate_lock:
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
        # HTTPX logs request URLs at INFO: credentials must stay out of the URL.
        data = fetch_json('https://www.googleapis.com/books/v1/volumes?' + urlencode({
            'q': 'isbn:' + isbn, 'maxResults': 5}), headers={'X-Goog-Api-Key': key})
        entries = data.get('items', [])
        if not isinstance(entries, list):
            raise CatalogError('invalid_response', 'Google Books 书目格式无效')
        result, malformed = [], False
        for entry in entries:
            if (not isinstance(entry, dict) or not isinstance(entry.get('id'), str)
                    or not re.fullmatch(r'[A-Za-z0-9_-]+', entry['id'])):
                malformed = True
                continue
            book = entry.get('volumeInfo')
            if not isinstance(book, dict) or not isinstance(book.get('title'), str) or not book['title'].strip():
                malformed = True
                continue
            identifiers = book.get('industryIdentifiers', [])
            if (not isinstance(identifiers, list) or any(not isinstance(pair, dict)
                    or not isinstance(pair.get('type'), str) or not isinstance(pair.get('identifier'), str)
                    for pair in identifiers)):
                malformed = True
                continue
            if not matching_isbn([pair['identifier'] for pair in identifiers
                                  if pair['type'] in ('ISBN_10', 'ISBN_13')], isbn):
                continue
            authors = book.get('authors')
            cover = book.get('imageLinks') if isinstance(book.get('imageLinks'), dict) else {}
            result.append(catalog_candidate(isbn, {
                'title': book['title'], 'author': '、'.join(a for a in authors if isinstance(a, str)) if isinstance(authors, list) else '',
                'publisher': book.get('publisher'), 'published_year': publication_year(book.get('publishedDate')),
            }, 'Google Books', 'https://books.google.com/books?id=' + entry['id'],
                safe_url(cover.get('thumbnail'), {'books.google.com', 'books.googleusercontent.com'})))
        if malformed:
            raise CatalogError('invalid_response', 'Google Books 部分书目格式无效，已排除损坏条目', candidates=result)
        if entries and not result:
            raise CatalogError('isbn_mismatch', 'Google Books 返回的书目没有与输入一致的 ISBN')
        return result

    def lookup(self, isbn):
        with self.cache_lock:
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
                candidates = exc.candidates
                if not candidates:
                    continue
            except (TypeError, KeyError, ValueError, RecursionError):
                attempts.append({'provider': provider, 'status': 'invalid_response', 'message': '书目响应格式无效'})
                continue
            if candidates:
                result = (candidates, attempts)
                with self.cache_lock:
                    self.cache[isbn] = (time.monotonic(), copy.deepcopy(result))
                    self.cache.move_to_end(isbn)
                    while len(self.cache) > 128:
                        self.cache.popitem(last=False)
                return result
        return [], attempts


def validate_photo_structure(raw):
    """Distinguish a valid empty extraction from a malformed model response."""
    if (not isinstance(raw, dict) or not isinstance(raw.get('parameters'), dict)
            or not isinstance(raw.get('capabilities', []), list)):
        raise ValueError('invalid extraction container')
    for fact in [*raw['parameters'].values(), *raw.get('capabilities', [])]:
        if (not isinstance(fact, dict) or any(not isinstance(fact.get(key), str)
                for key in ('value', 'source', 'confidence')) or not isinstance(fact.get('evidence', ''), str)):
            raise ValueError('invalid fact shape')


def photo_candidate(app, snapshot, isbn):
    from recognition import extract_attributes
    from inventory.models.errors import ModelError, failure
    from operation_http import context as operation_context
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
        raw = extract_attributes(paths, BOOK_CATEGORY, ctx=operation_context())
    except ModelError as exc:
        if exc.details['reason'] == 'unparseable':
            raise CatalogError('invalid_response', '照片识别返回的属性格式无效，请重新识别或手动核对', model_error=exc) from None
        raise CatalogError('vision_error', exc.message, model_error=exc) from None
    except (ValueError, TypeError, KeyError, RecursionError):
        raise CatalogError('invalid_response', '照片识别返回的属性格式无效，请重新识别或手动核对') from None
    except Exception as exc:
        error = failure(exc)
        raise CatalogError('vision_error', error.message, model_error=error) from None
    try:
        validate_photo_structure(raw)
        document = accept_extraction(BOOK_CATEGORY, raw)
    except (TypeError, KeyError, ValueError, RecursionError):
        from inventory.models.vision import record_model_output
        record_model_output(operation_context(), paths, 'invalid_output', raw)
        raise CatalogError('invalid_response', '照片识别返回的属性格式无效，请重新识别或手动核对',
                           model_error=ModelError('invalid_output')) from None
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
                attempt = {'provider': '照片识别', 'status': exc.code, 'message': exc.message}
                if exc.model_error is not None:
                    error = exc.model_error
                    attempt.update(error_code=error.code, retry=error.retry,
                                   details={**error.details, 'context': 'book'})
                attempts.append(attempt)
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
