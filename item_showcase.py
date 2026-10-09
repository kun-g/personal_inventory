"""Additive item showcase API: immutable provenance, explicit selection and receipts."""
import hashlib
import json
from urllib.parse import urlsplit

from flask import abort, jsonify

from app import identifier, text
from operation_receipts import replay
from showcase_processing import PHOTO_ID, background_for, variant_name


def web_url(value):
    value = text(value, 2000)
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or any(ord(c) <= 32 for c in value)):
            raise ValueError()
        parsed.port
    except ValueError:
        abort(400, '来源必须是有效的 HTTPS URL，不能包含登录信息')
    return value


def install(app, body, now):
    folder = app.config['DATA_DIR'] / 'photos'
    with app.app_context():
        app.db().executescript('''
        CREATE TABLE IF NOT EXISTS showcase_candidates(
            id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
            kind TEXT NOT NULL CHECK(kind IN ('reference','generated')), photo_id TEXT NOT NULL,
            source_url TEXT, image_url TEXT, source TEXT NOT NULL, note TEXT NOT NULL,
            created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS showcase_candidate_item ON showcase_candidates(item_id);
        CREATE TABLE IF NOT EXISTS item_showcases(
            item_id TEXT PRIMARY KEY REFERENCES items(id),
            kind TEXT NOT NULL DEFAULT 'cutout' CHECK(kind IN ('cutout','reference','generated','original')),
            photo_id TEXT, candidate_id TEXT REFERENCES showcase_candidates(id),
            version INTEGER NOT NULL DEFAULT 1, confirmed_by_user INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS showcase_history(
            id INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
            before_json TEXT NOT NULL, after_json TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
        INSERT OR IGNORE INTO item_showcases(item_id,updated_at) SELECT id,created_at FROM items;
        CREATE TRIGGER IF NOT EXISTS new_item_showcase AFTER INSERT ON items BEGIN
            INSERT INTO item_showcases(item_id,updated_at) VALUES(new.id,new.created_at);
        END;
        ''')
        app.db().commit()

    def item(item_id):
        row = app.db().execute('SELECT * FROM items WHERE id=?', (identifier(item_id),)).fetchone()
        if row is None:
            abort(404, '物品不存在')
        return {**dict(row), 'photos': json.loads(row['photos'])}

    def photo_state(photo_id):
        if (folder / photo_id).is_file():
            return 'ready'
        row = app.db().execute('SELECT status FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()
        return row['status'] if row else 'missing'

    def candidate_view(row):
        candidate = dict(row)
        candidate.update(label='AI 生成' if row['kind'] == 'generated' else '参考图',
                         status=photo_state(row['photo_id']), url='/photos/' + row['photo_id'])
        return candidate

    def current(record):
        selected = dict(app.db().execute('SELECT * FROM item_showcases WHERE item_id=?', (record['id'],)).fetchone())
        selected['confirmed_by_user'] = bool(selected['confirmed_by_user'])
        selected['background'] = background_for(record['category'])
        photo_id = selected['photo_id'] or next(iter(record['photos']), None)
        url = '/photos/' + photo_id if photo_id in record['photos'] else None
        resolved_kind, label = 'original', '实拍'
        source_url = None
        if selected['kind'] in ('reference', 'generated'):
            row = app.db().execute('SELECT * FROM showcase_candidates WHERE id=? AND item_id=?',
                                   (selected['candidate_id'], record['id'])).fetchone()
            if row:
                label = 'AI 生成' if row['kind'] == 'generated' else '参考图'
                source_url = row['source_url']
                if photo_state(row['photo_id']) == 'ready':
                    url, resolved_kind = '/photos/' + row['photo_id'], row['kind']
        elif selected['kind'] == 'cutout' and url and app.showcase_available(photo_id):
            url, resolved_kind = '/photos/' + variant_name(photo_id, 'cutout'), 'cutout'
            label = '实拍抠图'
        if resolved_kind == 'original':
            # Removed source, pending candidate or failed extraction: show an actual photo.
            photo_id = photo_id if photo_id in record['photos'] else next(iter(record['photos']), None)
            url, label = ('/photos/' + photo_id if photo_id else None), '实拍'
        selected.update(url=url, resolved_kind=resolved_kind, label=label, source_url=source_url,
                        fallback=resolved_kind != selected['kind'])
        selected['showcase_url'] = '/photos/' + variant_name(photo_id, 'showcase') if resolved_kind == 'cutout' else url
        if resolved_kind == 'cutout':
            attempt = app.db().execute('SELECT attempts FROM showcase_jobs WHERE photo_id=?', (photo_id,)).fetchone()[0]
            selected['url'] += f'?v={attempt}'
            selected['showcase_url'] += f'?v={attempt}'
        return selected

    def view(record):
        options = []
        for photo_id in record['photos']:
            row = app.db().execute('SELECT * FROM showcase_jobs WHERE photo_id=?', (photo_id,)).fetchone()
            job = dict(row) if row else {'photo_id': photo_id, 'status': 'queued', 'attempts': 0, 'error': None, 'result': '{}'}
            job['result'] = json.loads(job['result'])
            options.extend([
                {'kind': 'original', 'photo_id': photo_id, 'label': '实拍', 'status': photo_state(photo_id),
                 'url': '/photos/' + photo_id},
                {'kind': 'cutout', 'photo_id': photo_id, 'label': '实拍抠图', 'job': job,
                 'available': app.showcase_available(photo_id), 'preview_status': photo_state(photo_id),
                 'url': '/photos/' + variant_name(photo_id, 'cutout'),
                 'showcase_url': '/photos/' + variant_name(photo_id, 'showcase')},
            ])
        options.extend(candidate_view(row) for row in app.db().execute(
            'SELECT * FROM showcase_candidates WHERE item_id=? ORDER BY created_at,id', (record['id'],)))
        return {'item_id': record['id'], 'current': current(record), 'candidates': options,
                'history': [dict(row) for row in app.db().execute(
                    'SELECT * FROM showcase_history WHERE item_id=? ORDER BY id DESC', (record['id'],))]}

    @app.get('/api/items/showcases')
    def showcases():
        return jsonify([current({**dict(row), 'photos': json.loads(row['photos'])})
                        for row in app.db().execute('SELECT * FROM items')])

    @app.get('/api/items/<item_id>/showcase')
    def get_showcase(item_id):
        return jsonify(view(item(item_id)))

    def mutate(item_id, kind, callback):
        payload = body()
        item_id = identifier(item_id)
        operation_id = identifier(payload.get('operation_id'))
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, kind, item_id, digest)
            if previous is not None:
                return previous
            record = item(item_id)
            reason = text(payload.get('reason', ''), 250)
            if not reason:
                abort(400, '请填写原因')
            result = callback(conn, record, payload, operation_id, reason)
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, kind, item_id, digest, json.dumps(result), now()))
        return result

    def valid_photo(value):
        if not isinstance(value, str) or not PHOTO_ID.fullmatch(value) or not app.photo_exists(value):
            abort(400, '照片编号无效或尚未上传完成')
        return value

    @app.post('/api/items/<item_id>/showcase/candidates')
    def add_candidate(item_id):
        def add(conn, record, payload, operation_id, reason):
            kind = payload.get('kind')
            if kind not in ('reference', 'generated'):
                abort(400, '候选类型必须为 reference 或 generated')
            photo_id = valid_photo(payload.get('photo_id'))
            if conn.execute('''SELECT 1 FROM items, json_each(items.photos) photo
                               WHERE photo.value=? LIMIT 1''', (photo_id,)).fetchone():
                abort(400, '候选图片已被物品关联为实拍；请另行上传参考图或生成图')
            if kind == 'reference':
                if payload.get('official_source') is not True:
                    abort(400, '请先核对参考图来自官方，并声明 official_source=true')
                source_url, image_url = web_url(payload.get('source_url')), web_url(payload.get('image_url'))
                source = text(payload.get('source'), 250)
                if not source:
                    abort(400, '请填写官方来源名称')
            else:
                if payload.get('generation_requested_by_user') is not True:
                    abort(400, '仅在用户明确要求生成时提交生成图候选')
                source_url, image_url, source = None, None, 'AI 生成'
            note = text(payload.get('note', ''), 2000)
            conn.execute('INSERT INTO showcase_candidates VALUES(?,?,?,?,?,?,?,?,?)',
                         (operation_id, record['id'], kind, photo_id, source_url, image_url, source, note, now()))
            return candidate_view(conn.execute('SELECT * FROM showcase_candidates WHERE id=?', (operation_id,)).fetchone())
        return jsonify(mutate(item_id, 'showcase_candidate', add)), 201

    @app.put('/api/items/<item_id>/showcase')
    def select(item_id):
        def apply(conn, record, payload, operation_id, reason):
            if payload.get('confirmed_by_user') is not True:
                abort(400, '展示图选择必须先由用户明确确认')
            before = dict(conn.execute('SELECT * FROM item_showcases WHERE item_id=?', (record['id'],)).fetchone())
            if type(payload.get('version')) is not int or payload['version'] != before['version']:
                abort(409, '展示图选择已改变，请重新查看候选后确认')
            kind = payload.get('kind')
            candidate_id, photo_id = None, None
            if kind in ('reference', 'generated'):
                candidate_id = identifier(payload.get('candidate_id'))
                row = conn.execute('SELECT * FROM showcase_candidates WHERE id=? AND item_id=? AND kind=?',
                                   (candidate_id, record['id'], kind)).fetchone()
                if not row:
                    abort(400, '候选不属于这个物品或类型不符')
                if photo_state(row['photo_id']) != 'ready':
                    abort(409, '候选图片尚未就绪，请等待预览或重试预览')
            elif kind in ('cutout', 'original'):
                photo_id = valid_photo(payload.get('photo_id'))
                if photo_id not in record['photos']:
                    abort(400, '请选择该物品的实拍照片')
            else:
                abort(400, '展示图类型无效')
            conn.execute('''UPDATE item_showcases SET kind=?,photo_id=?,candidate_id=?,version=version+1,
                            confirmed_by_user=1,updated_at=? WHERE item_id=?''',
                         (kind, photo_id, candidate_id, now(), record['id']))
            after = dict(conn.execute('SELECT * FROM item_showcases WHERE item_id=?', (record['id'],)).fetchone())
            conn.execute('INSERT INTO showcase_history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
                         (record['id'], json.dumps(before), json.dumps(after), reason, now()))
            return current(record)
        return jsonify(mutate(item_id, 'showcase_select', apply))

    @app.post('/api/items/<item_id>/showcase/retry')
    def retry_showcase(item_id):
        def enqueue(conn, record, payload, operation_id, reason):
            photo_id = valid_photo(payload.get('photo_id'))
            if photo_id not in record['photos']:
                abort(400, '只能重新抠图该物品的实拍照片')
            conn.execute('''INSERT INTO showcase_jobs(photo_id,status,background) VALUES(?,'queued',?)
                ON CONFLICT(photo_id) DO UPDATE SET status='queued',error=NULL,result='{}'
                WHERE showcase_jobs.status NOT IN ('queued','running')''', (photo_id, background_for(record['category'])))
            row = dict(conn.execute('SELECT * FROM showcase_jobs WHERE photo_id=?', (photo_id,)).fetchone())
            row['result'] = json.loads(row['result'])
            return row
        result = mutate(item_id, 'showcase_retry', enqueue)
        app.wake_showcases()
        return jsonify(result), 202
