"""Store original bytes first; durable preview processing runs independently."""
import hashlib
import io
import secrets
import threading
from flask import abort, jsonify, request, Response
from PIL import Image, ImageOps


def render_preview(raw):
    with Image.open(io.BytesIO(raw)) as photo:
        if photo.format not in ('JPEG', 'MPO', 'PNG', 'WEBP', 'HEIF'):
            raise ValueError('unsupported format')
        photo.load()
        preview = ImageOps.exif_transpose(photo).convert('RGB')
        preview.thumbnail((1600, 1600))
        result = io.BytesIO()
        preview.save(result, 'JPEG', quality=86)
        return result.getvalue()


def install(app):
    folder = app.config['DATA_DIR'] / 'photos'
    wake = threading.Event()
    with app.app_context():
        app.db().execute('''CREATE TABLE IF NOT EXISTS photo_jobs(
          id TEXT PRIMARY KEY, original TEXT NOT NULL, status TEXT NOT NULL,
          error TEXT, attempts INTEGER NOT NULL DEFAULT 0)''')
        if 'origin' not in {r['name'] for r in app.db().execute('PRAGMA table_info(photo_jobs)')}:
            # Existing uploads (including unlinked, historical and batch photos) are user photos.
            app.db().execute("ALTER TABLE photo_jobs ADD COLUMN origin TEXT NOT NULL DEFAULT 'user' CHECK(origin IN ('user','reference','generated'))")
        if app.config['START_WORKERS']:
            app.db().execute("UPDATE photo_jobs SET status='queued' WHERE status='running'")
        app.db().commit()

    def exists(photo_id):
        if (folder / photo_id).is_file():
            return True
        row = app.db().execute('SELECT original FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()
        return bool(row and (folder / row['original']).is_file())

    app.photo_exists = exists

    def origin(photo_id):
        row = app.db().execute('SELECT origin FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()
        return row['origin'] if row else 'user'  # Legacy previews predate the durable queue.

    def require_user_photo(photo_id):
        if origin(photo_id) != 'user' or app.db().execute(
                'SELECT 1 FROM showcase_candidates WHERE photo_id=? LIMIT 1', (photo_id,)).fetchone():
            abort(400, '参考图或 AI 生成图不能用作实拍照片；请通过 /api/photos 上传实拍')

    app.photo_origin = origin
    app.require_user_photo = require_user_photo

    def legacy_photo(photo_id):
        # Missing queue metadata must not allow deleted/legacy originals to be relabelled.
        if any(folder.glob(photo_id[:64] + '.*')):
            return True
        return app.db().execute('''SELECT 1 FROM (
            SELECT photo.value FROM items, json_each(items.photos) photo
            UNION ALL SELECT photo.value FROM batches, json_each(batches.photos) photo
            UNION ALL SELECT photo.value FROM batches, json_each(batches.candidates) candidate,
                json_each(candidate.value,'$.photos') photo
            UNION ALL SELECT photo.value FROM history, json_each(history.before_json,'$.photos') photo
            UNION ALL SELECT photo.value FROM history, json_each(history.after_json,'$.photos') photo
            UNION ALL SELECT photo_id FROM showcase_candidates
        ) WHERE value=? LIMIT 1''', (photo_id,)).fetchone() is not None

    def atomic_write(name, content):
        target = folder / name
        if not target.exists():
            temp = folder / (secrets.token_hex(16) + '.tmp')
            temp.write_bytes(content)
            temp.replace(target)

    @app.post('/api/photos')
    def upload():
        return store_upload('user')

    @app.post('/api/showcase/photos/<kind>')
    def upload_showcase(kind):
        if kind not in ('reference', 'generated'):
            abort(400, '候选图片来源必须为 reference 或 generated')
        return store_upload(kind)

    def store_upload(photo_origin):
        file = request.files.get('photo')
        if file is None:
            abort(400, '请选择照片')
        raw = file.read(20 * 1024 * 1024 + 1)
        if len(raw) > 20 * 1024 * 1024:
            abort(413, '单张照片需小于 20 MB')
        # Cheap container signature/size check only. No image decoding in this request.
        if raw.startswith(b'\xff\xd8\xff'):
            ext = 'jpg'
        elif raw.startswith(b'\x89PNG\r\n\x1a\n'):
            ext = 'png'
        elif raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
            ext = 'webp'
        elif raw[4:8] == b'ftyp' and any(b in raw[8:64] for b in (b'heic',b'heix',b'mif1',b'hevc')):
            ext = 'heic'
        else:
            abort(400, '请选择 JPEG、PNG、WebP 或 HEIC 照片')
        digest = hashlib.sha256(raw).hexdigest()
        original, photo_id = digest + '.' + ext, digest + '.preview.jpg'
        with app.db():
            app.db().execute('BEGIN IMMEDIATE')
            prior = app.db().execute('SELECT origin FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()
            if (prior and prior['origin'] != photo_origin) or (
                    not prior and photo_origin != 'user' and legacy_photo(photo_id)):
                abort(400, '照片来源已确定，不能将实拍、参考图或 AI 生成图互相转换')
            if photo_origin == 'user':
                require_user_photo(photo_id)
            atomic_write(original, raw)
            app.db().execute('INSERT OR IGNORE INTO photo_jobs(id,original,status,origin) VALUES(?,?,?,?)',
                (photo_id, original, 'ready' if (folder / photo_id).is_file() else 'queued', photo_origin))
        wake.set()
        return jsonify(id=photo_id, original=original)

    @app.get('/api/photos/status')
    def statuses():
        return jsonify([dict(r) for r in app.db().execute('SELECT id,status,error FROM photo_jobs')])

    @app.post('/api/photos/<photo_id>/retry')
    def retry(photo_id):
        with app.db():
            app.db().execute("UPDATE photo_jobs SET status='queued',error=NULL WHERE id=? AND status='failed'", (photo_id,))
        wake.set()
        return jsonify(ok=True)

    def placeholder(photo_id):
        row = app.db().execute('SELECT status FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()
        if not row:
            abort(404)
        message = '照片已保存，预览准备中' if row['status'] != 'failed' else '原照片已保存，预览失败'
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300"><rect width="400" height="300" fill="#e7eddd"/><text x="200" y="150" text-anchor="middle" fill="#214f3c" font-size="20">{message}</text></svg>'
        return Response(svg, mimetype='image/svg+xml')

    app.photo_placeholder = placeholder

    def run_one():
        with app.app_context():
            conn = app.db()
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                job = conn.execute("SELECT * FROM photo_jobs WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
                if not job:
                    return False
                conn.execute("UPDATE photo_jobs SET status='running',attempts=attempts+1 WHERE id=?", (job['id'],))
            try:
                output = app.config.get('PREVIEW_PROCESSOR', render_preview)((folder / job['original']).read_bytes())
                atomic_write(job['id'], output)
                state, error = 'ready', None
            except Exception:
                state, error = 'failed', '原照片已保存，但无法生成预览；可重试或补选照片。'
            with conn:
                conn.execute('UPDATE photo_jobs SET status=?,error=? WHERE id=?', (state,error,job['id']))
            if hasattr(app, 'wake_showcases'):
                app.wake_showcases()
        return True

    def worker():
        while True:
            if not run_one():
                wake.wait(2)
                wake.clear()

    app.run_photo_job = run_one
    if app.config['START_WORKERS'] and not app.testing:
        threading.Thread(target=worker, daemon=True, name='inventory-previews').start()
