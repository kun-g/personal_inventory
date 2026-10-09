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
        if app.config['START_WORKERS']:
            app.db().execute("UPDATE photo_jobs SET status='queued' WHERE status='running'")
        app.db().commit()

    def exists(photo_id):
        if (folder / photo_id).is_file():
            return True
        row = app.db().execute('SELECT original FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()
        return bool(row and (folder / row['original']).is_file())

    app.photo_exists = exists

    def atomic_write(name, content):
        target = folder / name
        if not target.exists():
            temp = folder / (secrets.token_hex(16) + '.tmp')
            temp.write_bytes(content)
            temp.replace(target)

    @app.post('/api/photos')
    def upload():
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
        atomic_write(original, raw)
        with app.db():
            app.db().execute('INSERT OR IGNORE INTO photo_jobs(id,original,status) VALUES(?,?,?)',
                (photo_id, original, 'ready' if (folder / photo_id).is_file() else 'queued'))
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
