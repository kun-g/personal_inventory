"""Local annotation tool, adapted from the tested standalone review prototype.

Never imports inventory or writes stock. See the bulk-intake skill's format reference.
"""
import argparse
import copy
import fcntl
import hashlib
import io
import json
import math
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent
MAX_BODY = 4_000_000
CHOICES = {'existing': '已有同一件', 'new': '新物品', 'ignore': '忽略', 'reshoot': '需补拍'}
PRECISIONS = {'exact', 'estimate', 'unknown'}
FIELDS = ('choice', 'target_item_id', 'name', 'model', 'category', 'location_id',
          'precision', 'quantity', 'unit', 'notes', 'boxes')
KINDS = ('created', 'existing', 'ignored', 'reshoot', 'split_pending', 'failed')
ID = re.compile(r'^[\w.-]{1,100}$')
IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp'}


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def atomic_write(path, document):
    """Durable replacement; the prior document survives a failed write."""
    data = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False).encode()
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.tmp-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def file_lock(path):
    # All tool and agent mutations use this same lock; reads never create files.
    with path.with_suffix(path.suffix + '.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def location_paths(locations):
    by_id = {row['id']: row for row in locations}
    result = {}
    for loc_id in by_id:
        parts, seen, current = [], set(), loc_id
        while current and current not in seen and current in by_id:
            seen.add(current)
            parts.append(by_id[current]['name'])
            current = by_id[current].get('parent_id')
        result[loc_id] = ' / '.join(reversed(parts))
    return result


def valid_box(box):
    return (isinstance(box, list) and len(box) == 4
            and all(type(n) in (int, float) and math.isfinite(n) for n in box)
            and 0 <= box[0] < 1 and 0 <= box[1] < 1
            and 0 < box[2] <= 1 and 0 < box[3] <= 1
            and box[0] + box[2] <= 1 and box[1] + box[3] <= 1)


def valid_boxes(boxes):
    return isinstance(boxes, list) and len(boxes) <= 100 and all(valid_box(b) for b in boxes)


def pick(row, fields):
    return {key: copy.deepcopy(row[key]) for key in fields if key in row}


class EntryValidationError(ValueError):
    def __init__(self, entry_id, name, error):
        self.entry_id = entry_id
        super().__init__(f'{entry_id}「{name or "未命名"}」：{error}')


class Conflict(ValueError):
    def __init__(self, document):
        self.document = document
        super().__init__('另一处已保存更新；本机草稿保留，请合并后再保存')


def text_field(value, limit, label):
    if value is None:
        return ''
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(label + ' 格式或长度无效')
    # Annotations are not normalized: whitespace may carry the user's intent.
    return value


def successful_stock_row(row):
    """Per-row evidence survives a failed overall round."""
    return (isinstance(row, dict) and bool(row.get('review_id'))
            and bool(row.get('item_id')) and row.get('status') != 'failed')


def same_annotation(a, b):
    if a is None or b is None:
        return False
    return all(a.get(k, {} if k == 'boxes' else '') == b.get(k, {} if k == 'boxes' else '') for k in FIELDS)


class ReviewStore:
    def __init__(self, review_dir, seed=None, answers=None, processing=None, media_roots=None):
        self.directory = Path(review_dir).resolve(strict=True)
        self.seed_path = Path(seed).resolve() if seed else self.directory / 'seed.json'
        self.answers_path = Path(answers).resolve() if answers else self.directory / 'answers.json'
        self.processing_path = Path(processing).resolve() if processing else self.directory / 'processing.json'
        if len({self.seed_path, self.answers_path, self.processing_path}) != 3:
            raise ValueError('seed、answers 和 processing 必须是不同文件')
        self.roots = [Path(p).resolve(strict=True) for p in (media_roots or [self.directory])]
        self.seed = read_json(self.seed_path)
        if not isinstance(self.seed.get('review_id'), str) or not self.seed['review_id']:
            raise ValueError('seed 缺少 review_id')
        self.review_id = self.seed['review_id']
        candidates = self.seed.get('candidates', [])
        ids = [c['review_id'] for c in candidates]
        if len(set(ids)) != len(ids) or any(not ID.fullmatch(i) for i in ids):
            raise ValueError('候选编号必须唯一且仅含字母、数字、点、短横线或下划线')
        self.media = {}
        self.photos = {}
        self.path_ids = {}
        for photo in self.seed.get('photos', []):
            self.register_photo(photo['path'], photo['id'])
        self.published = self.public_seed()
        self.by_id = {c['review_id']: c for c in self.published['candidates']}
        # Validate existing documents without migrating them on disk.
        self.read_answers()
        # A broken optional receipt must not prevent recovering annotations.

    def register_photo(self, path, photo_id=None):
        if not isinstance(path, str):
            raise ValueError('图片路径需要字符串')
        resolved = Path(path)
        if not resolved.is_absolute():
            resolved = self.seed_path.parent / resolved
        resolved = resolved.resolve()
        photo_id = photo_id or self.path_ids.get(resolved) or 'p-' + hashlib.sha256(str(resolved).encode()).hexdigest()[:20]
        if not isinstance(photo_id, str) or not ID.fullmatch(photo_id):
            raise ValueError('照片编号无效')
        if photo_id in self.photos and self.photos[photo_id] != resolved:
            raise ValueError('同一照片编号不能指向不同文件')
        if resolved in self.path_ids and self.path_ids[resolved] != photo_id:
            raise ValueError('同一照片请复用同一个编号')
        self.photos[photo_id] = resolved
        self.path_ids[resolved] = photo_id
        if (resolved.is_file() and any(resolved.is_relative_to(root) for root in self.roots)
                and resolved.suffix.lower() in IMAGE_SUFFIXES):
            self.media[photo_id] = resolved
        return photo_id

    def unavailable_reason(self, photo_id):
        path = self.photos.get(photo_id)
        if path is None or not path.is_file():
            return '照片文件不存在'
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            return '照片格式不支持'
        if not any(path.resolve().is_relative_to(root) for root in self.roots):
            return '照片不在媒体白名单内'
        return '照片无法显示'

    def public_images(self, row):
        result = []
        stamps = row.get('timestamps_seconds') or []
        seen = set()
        for i, image in enumerate(row.get('images') or []):
            if isinstance(image, str):
                photo_id = self.register_photo(image)
                boxes, seconds = [], stamps[i] if i < len(stamps) else None
            else:
                photo_id = image.get('photo_id')
                if 'path' in image:
                    photo_id = self.register_photo(image['path'], photo_id)
                if photo_id not in self.photos:
                    raise ValueError(f'{row.get("review_id", "")} 引用了未声明的照片编号')
                boxes, seconds = image.get('boxes', []), image.get('seconds')
            if photo_id in seen:
                raise ValueError('一项内同张照片请合并到同一个 images 条目，可有多个框')
            seen.add(photo_id)
            ok = valid_boxes(boxes)
            if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
                seconds = None
            available = photo_id in self.media
            image_row = {'photo_id': photo_id, 'url': '/media/' + photo_id if available else None,
                         'boxes': boxes if ok else [], 'box_warning': '' if ok else '无定位：原始框坐标无效',
                         'seconds': seconds}
            if not available:
                image_row['unavailable'] = self.unavailable_reason(photo_id)
            result.append(image_row)
        return result

    def public_seed(self):
        seed = self.seed
        locations = seed.get('locations') or []
        paths = location_paths(locations)
        inventory = []
        for item in seed.get('inventory') or []:
            row = pick(item, ('id', 'name', 'model', 'category', 'location_id', 'quantity', 'precision', 'unit', 'version'))
            row['location_path'] = paths.get(item.get('location_id'), '')
            row['photos'] = [i['url'] for i in self.public_images(item) if i['url']]
            inventory.append(row)
        source_rows = seed.get('candidates') or []
        candidate_ids = {item.get('review_id') for item in source_rows}
        candidates = []
        for index, item in enumerate(source_rows, 1):
            row = pick(item, ('review_id', 'name', 'model', 'category', 'region', 'next_check', 'inventory_state',
                              'target_item_id', 'possible_existing', 'location_id', 'quantity', 'precision', 'unit', 'notes'))
            parent = item.get('parent_review_id', None)
            review_id = item.get('review_id', '')
            if parent not in (None, ''):
                if type(parent) is not str:
                    reason = '拆分来源不是字符串'
                elif parent == review_id:
                    reason = '拆分来源不能指向自己'
                elif parent not in candidate_ids:
                    reason = '拆分来源不在这份 seed 中'
                else:
                    reason = ''
                if reason:
                    # Candidate id and reason only; the raw value can be a path or a large object.
                    print(f'警告：{review_id} 的{reason}', file=sys.stderr)
                else:
                    row['parent_review_id'] = parent
            row['number'] = str(item.get('number') or index)
            row['images'] = self.public_images(item)
            candidates.append(row)
        return {'schema_version': 2, 'review_id': self.review_id, 'title': seed.get('title', '批量库存核对'),
                'snapshot_at': seed.get('snapshot_at'), 'inventory_count': len(inventory),
                'locations': [dict(pick(r, ('id', 'name', 'parent_id')), path=paths[r['id']]) for r in locations],
                'inventory': inventory, 'candidates': candidates,
                'comparison_notes': seed.get('comparison_notes', []),
                # Isolate browser drafts for copies of the same review as well as different reviews.
                'storage_id': hashlib.sha256(str(self.answers_path).encode()).hexdigest()[:24]}

    def read_answers(self):
        if not self.answers_path.exists():
            return {'schema_version': 2, 'review_id': self.review_id, 'revision': 0,
                    'saved_at': None, 'answers': {}, 'manual': []}
        document = read_json(self.answers_path)
        if document.get('schema_version') not in (1, 2) or document.get('review_id') != self.review_id or type(document.get('revision')) is not int or document['revision'] < 0:
            raise ValueError('答案批次或修订号无效；没有覆盖原文件')
        if not isinstance(document.get('answers'), dict) or not isinstance(document.get('manual', []), list):
            raise ValueError('答案结构无效；没有覆盖原文件')
        unknown = set(document['answers']) - set(self.by_id)
        if unknown:
            raise ValueError('seed 缺少已标注候选；先恢复候选，避免丢失标注')
        for row in document.get('manual', []):
            if not isinstance(row, dict):
                raise ValueError('补充项结构无效；没有覆盖原文件')
            parent = row.get('parent_review_id')
            if parent and parent not in self.by_id:
                raise ValueError(f'seed 缺少拆分项 {row.get("id", "")} 的来源 {parent}；先恢复来源候选，避免丢失标注')
        return document

    def answer_row(self, row, candidate, photo_ids):
        if not isinstance(row, dict):
            raise ValueError('答案格式无效')
        if set(row) - set(FIELDS) - {'choice_label'}:
            raise ValueError('答案含未知字段，请保留原文件并检查格式')
        result = {}
        for key, limit in [('choice', 30), ('target_item_id', 100), ('name', 150), ('model', 150),
                           ('category', 80), ('location_id', 100), ('precision', 20), ('unit', 20), ('notes', 4000)]:
            result[key] = text_field(row.get(key), limit, key)
        if result['choice'] and result['choice'] not in CHOICES:
            raise ValueError('核对选项无效')
        if result['target_item_id'] and result['target_item_id'] not in {r['id'] for r in self.published['inventory']}:
            # Receipts can link records created after the seed snapshot.
            if result['target_item_id'] not in {r.get('item_id') for r in self.processing_entries()}:
                raise ValueError('库存记录不在快照或实际回执中')
        if result['location_id'] and result['location_id'] not in {r['id'] for r in self.published['locations']}:
            raise ValueError('位置不在快照中')
        result['precision'] = result['precision'] or 'unknown'
        if result['precision'] not in PRECISIONS:
            raise ValueError('数量精度无效')
        q = row.get('quantity')
        if q == '':
            q = None
        if q is not None and (type(q) not in (int, float) or not math.isfinite(q) or q < 0 or q > 100000):
            raise ValueError('数量需要是 0..100000 的有限数字，或留空')
        if result['precision'] == 'unknown' and q is not None:
            raise ValueError('数量未知时件数需留空')
        result['quantity'] = q
        # Blank quantity and unit are valid annotations, even for an exact new item.
        if 'boxes' in row:
            boxes = row['boxes']
            if not isinstance(boxes, dict):
                raise ValueError('定位框应按照片编号分组')
            for photo_id, values in boxes.items():
                if photo_id not in photo_ids:
                    raise ValueError('定位框绑到了本项以外的照片：' + photo_id)
                if not valid_boxes(values):
                    raise ValueError('定位框无效：需要归一化 [x,y,w,h]，完整位于 0..1 内：' + photo_id)
            result['boxes'] = copy.deepcopy(boxes)
        result['choice_label'] = CHOICES.get(result['choice'], '')
        return result

    def validate_payload(self, payload):
        if not isinstance(payload, dict) or set(payload) - {'schema_version', 'review_id', 'base_revision', 'answers', 'manual'}:
            raise ValueError('保存正文格式无效')
        if payload.get('schema_version') not in (1, 2) or payload.get('review_id') != self.review_id:
            raise ValueError('核对批次不匹配')
        base = payload.get('base_revision')
        if type(base) is not int or base < 0:
            raise ValueError('修订号无效')
        answers, manual = payload.get('answers'), payload.get('manual')
        if not isinstance(answers, dict) or not isinstance(manual, list) or len(manual) > 2000:
            raise ValueError('答案结构无效')
        cleaned, manuals = {}, []
        for key, row in answers.items():
            candidate = self.by_id.get(key)
            try:
                if not candidate:
                    raise ValueError('候选编号不存在')
                cleaned[key] = self.answer_row(row, candidate, {i['photo_id'] for i in candidate['images']})
            except ValueError as error:
                raise EntryValidationError(key, (candidate or {}).get('name'), error) from error
        seen = set(self.by_id)
        for row in manual:
            key = row.get('id', '') if isinstance(row, dict) else ''
            try:
                if not key.startswith('m-') or not ID.fullmatch(key) or key in seen:
                    raise ValueError('补充项编号无效或重复')
                seen.add(key)
                parent = row.get('parent_review_id') or ''
                if parent and parent not in self.by_id:
                    raise ValueError('来源组不存在')
                photos = {i['photo_id'] for i in self.by_id[parent]['images']} if parent else set()
                extra = set(row) - set(FIELDS) - {'id', 'region', 'parent_review_id', 'choice_label'}
                if extra:
                    raise ValueError('补充项含未知字段')
                body = self.answer_row(pick(row, FIELDS), None, photos)
                body.update(id=key, region=text_field(row.get('region'), 100, '区域') or '补充', parent_review_id=parent)
                manuals.append(body)
            except (ValueError, AttributeError) as error:
                raise EntryValidationError(key, row.get('name') if isinstance(row, dict) else '', error) from error
        return base, cleaned, manuals

    def save(self, payload):
        base, answers, manual = self.validate_payload(payload)
        with file_lock(self.answers_path):
            current = self.read_answers()
            if base != current['revision']:
                raise Conflict(current)
            # Keep the complete previous version, including old unknown metadata.
            history = self.answers_path.parent / (self.answers_path.name + '.history')
            history.mkdir(exist_ok=True)
            snapshot = history / f'{base:08d}.json'
            if not snapshot.exists():
                atomic_write(snapshot, current)
            document = {**current, 'schema_version': 2, 'review_id': self.review_id,
                        'revision': base + 1, 'saved_at': datetime.now(timezone.utc).isoformat(),
                        'scope': '核对标注，独立于库存处理回执', 'answers': answers, 'manual': manual}
            atomic_write(self.answers_path, document)
        return document

    def read_processing(self):
        if not self.processing_path.exists():
            return {'schema_version': 2, 'review_id': self.review_id, 'rounds': []}
        document = read_json(self.processing_path)
        if document.get('review_id') != self.review_id:
            raise ValueError('处理回执批次不匹配')
        if 'schema_version' in document and (type(document['schema_version']) is not int or document['schema_version'] not in (1, 2)):
            raise ValueError('不支持的处理回执 schema_version；原文件未改动')
        if document.get('schema_version') == 2:
            if not isinstance(document.get('rounds'), list):
                raise ValueError('处理回执 rounds 格式无效')
            return document
        # The prototype's top-level arrays are cumulative; its rounds are only
        # metadata. Do not treat those summaries as a second set of receipts.
        legacy = {**document, 'round_id': 'legacy', 'legacy_rounds': document.get('rounds', [])}
        legacy.pop('rounds', None)
        return {'schema_version': 2, 'review_id': self.review_id, 'rounds': [legacy]}

    def processing_entries(self, document=None):
        latest = {}
        for round_ in (document or self.read_processing())['rounds']:
            sources = {**(round_.get('source_answers') or {}),
                       **{r['id']: r for r in round_.get('source_manual', [])}}
            for kind in KINDS:
                for raw in round_.get(kind, []):
                    if not isinstance(raw, dict) or not raw.get('review_id'):
                        continue
                    if kind in ('created', 'existing') and not successful_stock_row(raw):
                        continue
                    if raw.get('status') == 'failed' and kind != 'failed':
                        continue
                    key = raw['review_id']
                    previous = latest.get(key, {})
                    entry = {**pick(raw, ('review_id', 'item_id', 'name', 'quantity', 'precision', 'unit', 'location_id',
                                         'operation_id', 'history_id', 'changed', 'note', 'error')),
                             'kind': kind, 'source': pick(sources.get(key, {}), FIELDS),
                             'round_id': round_['round_id'], 'completed_at': round_.get('completed_at')}
                    # Only successful stock results establish identity. A failed or
                    # non-stock result may name an attempted target, not a confirmed item.
                    entry['item_id'] = entry.get('item_id') if kind in ('created', 'existing') else previous.get('item_id')
                    entry['was_created'] = kind == 'created' or previous.get('was_created', False)
                    latest[key] = entry
        return list(latest.values())

    def public_processing(self):
        document = self.read_processing()
        actual = {}
        for round_ in document['rounds']:
            for kind in ('created', 'existing'):
                for row in round_.get(kind, []):
                    if successful_stock_row(row):
                        key = row['review_id']
                        prior = actual.get(key, {})
                        actual[key] = {**pick(row, ('review_id', 'item_id', 'name', 'quantity', 'precision', 'unit', 'location_id', 'history_id')),
                                       'kind': 'created' if kind == 'created' or prior.get('kind') == 'created' else 'existing'}
        return {'review_id': self.review_id, 'entries': self.processing_entries(document),
                'inventory_results': list(actual.values()), 'round_count': len(document['rounds'])}

    def pending(self):
        annotations = self.read_answers()
        rows = {**annotations['answers'], **{r['id']: r for r in annotations.get('manual', [])}}
        entries = {e['review_id']: e for e in self.processing_entries()}
        result = []
        for key, row in rows.items():
            entry = entries.get(key)
            if entry and entry['kind'] != 'failed' and same_annotation(row, entry['source']):
                continue
            candidate = self.by_id.get(key, {})
            linked = (entry or {}).get('item_id') or (candidate.get('target_item_id') if candidate.get('inventory_state') == 'already_updated' else None)
            choice = row.get('choice')
            action = 'update' if linked and choice in ('new', 'existing') else 'create' if choice == 'new' else 'review'
            if choice == 'existing':
                linked = linked or row.get('target_item_id')
                action = 'update' if linked else 'review'
            result.append({'review_id': key, 'action': action, 'item_id': linked, 'annotation': row})
        return {'review_id': self.review_id, 'source_revision': annotations['revision'], 'pending': result}

    def append_round(self, round_):
        if not isinstance(round_, dict) or not isinstance(round_.get('round_id'), str) or not round_['round_id']:
            raise ValueError('回执需要唯一 round_id')
        if round_.get('status') not in ('applied', 'partial', 'failed'):
            raise ValueError('回执状态无效')
        if type(round_.get('source_revision')) is not int or not isinstance(round_.get('source_answers'), dict):
            raise ValueError('回执需要本轮来源修订和原始标注快照')
        with file_lock(self.processing_path):
            document = self.read_processing()
            for prior in document['rounds']:
                if prior['round_id'] == round_['round_id']:
                    if prior != round_:
                        raise ValueError('同一轮编号已有不同回执，未覆盖')
                    return document
            entries = {e['review_id']: e for e in self.processing_entries(document)}
            seen = set()
            sources = {**round_['source_answers'], **{r['id']: r for r in round_.get('source_manual', [])}}
            for kind in KINDS:
                for entry in round_.get(kind, []):
                    key = entry.get('review_id')
                    if not key or key in seen or key not in sources:
                        raise ValueError('回执条目缺少来源标注或同轮重复')
                    seen.add(key)
                    if kind in ('created', 'existing') and not entry.get('item_id'):
                        raise ValueError('实际入库回执必须含 item_id')
                    candidate = self.by_id.get(key, {})
                    previous_id = entries.get(key, {}).get('item_id') or (candidate.get('target_item_id') if candidate.get('inventory_state') == 'already_updated' else None)
                    if kind == 'created' and previous_id:
                        raise ValueError('该核对项已关联库存，应同步已有记录，不能重复新建')
                    if kind == 'existing' and previous_id and entry['item_id'] != previous_id:
                        raise ValueError('该核对项已关联另一库存记录，请核对身份')
            document['rounds'].append(copy.deepcopy(round_))
            atomic_write(self.processing_path, document)
            return document


def make_server(store, port=0, host='127.0.0.1'):
    if host not in ('127.0.0.1', 'localhost'):
        raise ValueError('此工具仅监听 loopback')

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, body, content_type='application/json; charset=utf-8'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def allowed_host(self):
            return self.headers.get('Host') in {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}

        def do_GET(self):
            if not self.allowed_host():
                self.respond(403, {'error': '仅接受本机地址'})
                return
            path = self.path.split('?', 1)[0]
            static = {'/': 'index.html', '/index.html': 'index.html', '/app.js': 'app.js', '/core.js': 'core.js', '/app.css': 'app.css'}
            try:
                if path in static:
                    file = ROOT / static[path]
                    mime = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'}[file.suffix]
                    self.respond(200, file.read_bytes(), mime + '; charset=utf-8')
                elif path == '/api/seed':
                    self.respond(200, store.published)
                elif path == '/api/answers':
                    self.respond(200, store.read_answers())
                elif path == '/api/processing':
                    self.respond(200, store.public_processing())
                elif path.startswith('/media/') and unquote(path[7:]) in store.media:
                    photo = store.media[unquote(path[7:])]
                    # Recheck a moved symlink; don't serve files outside the whitelist.
                    if not any(photo.resolve().is_relative_to(root) for root in store.roots):
                        raise ValueError('照片不在媒体白名单内')
                    with Image.open(photo) as original:
                        displayed = ImageOps.exif_transpose(original).convert('RGB')
                        out = io.BytesIO()
                        displayed.save(out, format='JPEG', quality=90)
                    self.respond(200, out.getvalue(), 'image/jpeg')
                else:
                    self.respond(404, {'error': '没有这个页面或图片'})
            except (OSError, ValueError, KeyError, TypeError):
                self.respond(500, {'error': '文件无法读取；原文件未改动，请检查本机数据格式'})

        def do_POST(self):
            if self.path != '/api/answers':
                self.respond(404, {'error': '没有这个页面'})
                return
            origin = 'http://' + self.headers.get('Host', '')
            if not self.allowed_host() or self.headers.get('Origin') != origin or self.headers.get('X-Review-Client') != 'inventory-review':
                self.respond(403, {'error': '只接受这个核对页自己的保存请求'})
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length <= 0 or length > MAX_BODY or self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                    raise ValueError('需要有效的 JSON 正文（最多 4 MB）')
                payload = json.loads(self.rfile.read(length).decode())
                self.respond(200, store.save(payload))
            except Conflict as error:
                self.respond(409, {'error': 'revision_conflict', 'message': str(error), **error.document})
            except EntryValidationError as error:
                self.respond(400, {'error': str(error), 'entry_id': error.entry_id})
            except (ValueError, UnicodeError) as error:
                self.respond(400, {'error': str(error)})
            except OSError:
                self.respond(500, {'error': '保存失败，原标注和页面草稿保留'})

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review-dir', required=True, type=Path)
    for name in ('seed', 'answers', 'processing'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--media-root', action='append', type=Path, help='允许的照片根目录，可重复；默认 review-dir')
    parser.add_argument('--port', type=int, default=0, help='0 自动分配空闲端口')
    parser.add_argument('--host', default='127.0.0.1', choices=['127.0.0.1', 'localhost'])
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--pending', action='store_true', help='只读输出尚未处理的标注增量')
    group.add_argument('--append-receipt', type=Path, help='幂等追加一轮 MCP 执行回执，不写库存')
    args = parser.parse_args()
    try:
        store = ReviewStore(args.review_dir, args.seed, args.answers, args.processing, args.media_root)
        if args.pending:
            print(json.dumps(store.pending(), ensure_ascii=False, indent=2))
        elif args.append_receipt:
            result = store.append_round(read_json(args.append_receipt))
            print(json.dumps({'round_count': len(result['rounds'])}))
        else:
            server = make_server(store, args.port, args.host)
            print(f'http://{args.host}:{server.server_port}/', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f'核对工具未启动或操作未完成：{error}\n')


if __name__ == '__main__':
    main()
