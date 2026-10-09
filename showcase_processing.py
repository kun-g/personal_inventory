"""Local, optional foreground extraction; durable jobs never gate inventory writes."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time

from flask import request
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from categories import TAXONOMY

PHOTO_ID = re.compile(r'[0-9a-f]{64}\.preview\.jpg\Z')
VARIANT_ID = re.compile(r'([0-9a-f]{64})\.(cutout\.webp|showcase\.jpg)\Z')
DARK = {'电子元器件', '开发板与模块', '电子工具与耗材', '数码设备', '电脑与配件', '家电'}
WARM = {'书籍与资料', '衣物', '配饰'}
CUTOUT_TIMEOUT = 60
JOB_LEASE_SECONDS = 2 * CUTOUT_TIMEOUT


class ToolUnavailableError(FileNotFoundError):
    """The optional local executable has not been installed yet."""


def cutout_tool():
    return Path(os.environ.get('INVENTORY_CUTOUT_TOOL', Path(__file__).parent / 'scripts/cutout/bin/cutout')).resolve()


def tool_available():
    binary = cutout_tool()
    return binary.is_file() and os.access(binary, os.X_OK)


def background_for(category):
    category = TAXONOMY['legacy_mappings'].get(category, category).split('/')[0]
    return 'dark' if category in DARK else 'warm' if category in WARM else 'studio'


def variant_name(photo_id, variant):
    return photo_id[:64] + ('.cutout.webp' if variant == 'cutout' else '.showcase.jpg')


def fill_holes(alpha):
    """Fill only enclosed background; retain soft edges connected to the exterior."""
    binary = alpha.point(lambda a: 255 if a >= 128 else 0)
    flooded = ImageOps.expand(binary, border=1, fill=0)
    ImageDraw.floodfill(flooded, (0, 0), 255)
    holes = ImageChops.invert(flooded.crop((1, 1, alpha.width + 1, alpha.height + 1)))
    return ImageChops.lighter(alpha, holes)


def vision_mask(preview, output):
    binary = cutout_tool()
    if not tool_available():
        raise ToolUnavailableError('Swift Vision 工具不可用；请按 README 编译并配置 INVENTORY_CUTOUT_TOOL')
    try:
        result = subprocess.run([str(binary), str(preview), str(output)], capture_output=True,
                                timeout=CUTOUT_TIMEOUT, check=True)
    except (FileNotFoundError, PermissionError) as exc:
        raise ToolUnavailableError('Swift Vision 工具无法启动') from exc
    return json.loads(result.stdout)


def compose(subject, background):
    colors = {'dark': ('#464a52', '#18191c'), 'warm': ('#f8f4ec', '#ece4d6'),
              'studio': ('#fcfcfc', '#dadde2')}
    top, bottom = colors[background]
    size = (1024, 1024)
    canvas = Image.composite(Image.new('RGB', size, bottom), Image.new('RGB', size, top),
                             Image.linear_gradient('L').resize(size))
    fitted = subject.copy()
    fitted.thumbnail((860, 860), Image.Resampling.LANCZOS)
    x, y = (1024 - fitted.width) // 2, (1024 - fitted.height) // 2
    shadow = Image.new('L', size)
    shadow.paste(fitted.getchannel('A').point(lambda a: int(a * .3)), (x, y + 12))
    canvas.paste((0, 0, 0), mask=shadow.filter(ImageFilter.GaussianBlur(12)))
    canvas.paste(fitted, (x, y), fitted.getchannel('A'))
    return canvas


def produce(preview, folder, background, cutter=vision_mask):
    # Work beside the outputs so final renames are atomic, including on external disks.
    with tempfile.TemporaryDirectory(prefix='.showcase-', dir=folder) as directory:
        temporary = Path(directory)
        metadata = cutter(preview, temporary)
        count = metadata['instance_count']
        if not isinstance(count, int) or count < 0:
            raise ValueError('invalid instance count')
        if count == 0:
            return 'fallback', {'instance_count': 0, 'reason': '未检出主体，使用预览图'}
        with Image.open(preview) as source, Image.open(temporary / 'mask.png') as mask:
            alpha = mask.convert('L')
            if alpha.size != source.size:
                raise ValueError('mask size differs from preview')
            alpha = fill_holes(alpha)
            bbox = alpha.point(lambda a: 255 if a > 8 else 0).getbbox()
            if not bbox:
                return 'fallback', {'instance_count': count, 'reason': '遮罩为空，使用预览图'}
            subject = source.convert('RGBA')
            subject.putalpha(alpha)
            subject = subject.crop(bbox)
        subject.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        subject.save(temporary / 'cutout.webp', 'WEBP', quality=85, method=4)
        compose(subject, background).save(temporary / 'showcase.jpg', 'JPEG', quality=86)
        for kind, extension in [('cutout', 'webp'), ('showcase', 'jpg')]:
            (temporary / f'{kind}.{extension}').replace(folder / variant_name(preview.name, kind))
        return 'ready', {'instance_count': count, 'width': subject.width, 'height': subject.height,
                         'coverage': round(sum(level * count for level, count in enumerate(alpha.histogram()))
                                           / (255 * alpha.width * alpha.height), 4)}


def install(app):
    folder = app.config['DATA_DIR'] / 'photos'
    wake = threading.Event()
    first_scan = True
    with app.app_context():
        app.db().execute('''CREATE TABLE IF NOT EXISTS showcase_jobs(
            photo_id TEXT PRIMARY KEY, status TEXT NOT NULL, background TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, error TEXT, result TEXT NOT NULL DEFAULT '{}', started_at REAL)''')
        if 'started_at' not in {r['name'] for r in app.db().execute('PRAGMA table_info(showcase_jobs)')}:
            app.db().execute('ALTER TABLE showcase_jobs ADD COLUMN started_at REAL')
        app.db().executescript('''
            CREATE INDEX IF NOT EXISTS showcase_job_status ON showcase_jobs(status,started_at);
            CREATE TABLE IF NOT EXISTS showcase_inputs_changed(id INTEGER PRIMARY KEY CHECK(id=1));
            CREATE TRIGGER IF NOT EXISTS showcase_item_insert AFTER INSERT ON items BEGIN
                INSERT OR IGNORE INTO showcase_inputs_changed VALUES(1);
            END;
            CREATE TRIGGER IF NOT EXISTS showcase_item_update AFTER UPDATE OF photos,category ON items
            WHEN old.photos!=new.photos OR old.category!=new.category BEGIN
                INSERT OR IGNORE INTO showcase_inputs_changed VALUES(1);
            END;
            CREATE TRIGGER IF NOT EXISTS showcase_item_delete AFTER DELETE ON items BEGIN
                INSERT OR IGNORE INTO showcase_inputs_changed VALUES(1);
            END;
        ''')
        if app.config['START_WORKERS']:
            app.db().execute("UPDATE showcase_jobs SET status='queued',started_at=NULL WHERE status='running'")
        app.db().commit()
    if app.config['START_WORKERS']:
        for path in folder.glob('.showcase-job-*'):
            if path.is_dir() and not path.is_symlink():
                try:
                    shutil.rmtree(path)
                except OSError:
                    app.logger.exception('Cannot clean abandoned showcase directory')

    def discover(conn):
        # A shared source gets one JPEG: the oldest owner's category wins deterministically.
        rows = conn.execute('''SELECT p.value photo_id, i.category FROM items i, json_each(i.photos) p
                               ORDER BY i.created_at, i.id''')
        seen = set()
        for row in rows:
            photo_id = row['photo_id']
            if photo_id in seen or not PHOTO_ID.fullmatch(photo_id):
                continue
            seen.add(photo_id)
            background = background_for(row['category'])
            conn.execute('''INSERT INTO showcase_jobs(photo_id,status,background) VALUES(?,'queued',?)
                ON CONFLICT(photo_id) DO UPDATE SET background=excluded.background,
                status='queued', error=NULL WHERE showcase_jobs.background!=excluded.background
                AND showcase_jobs.status!='running' ''', (photo_id, background))

    def pending(conn):
        # Legacy previews need not have a photo_jobs row. An absent/failed preview
        # stays queued and is eligible once the preview is repaired.
        return next((dict(row) for row in conn.execute(
            """SELECT s.* FROM showcase_jobs s LEFT JOIN photo_jobs p ON p.id=s.photo_id
               WHERE s.status='queued' AND (p.id IS NULL OR p.status='ready') ORDER BY s.rowid""")
            if (folder / row['photo_id']).is_file()), None)

    @app.after_request
    def notify_showcase_inputs(response):
        if request.endpoint in {'create_item', 'update_item', 'agent_create_item', 'commit',
                                'agent_commit_candidates', 'revert_item'} and response.status_code < 400:
            wake.set()  # Transactions have finished; the durable dirty flag survives lost wakes.
        return response

    def run_one():
        nonlocal first_scan
        with app.app_context():
            conn = app.db()
            cutoff = time.time() - JOB_LEASE_SECONDS
            dirty = conn.execute('SELECT 1 FROM showcase_inputs_changed').fetchone()
            expired = conn.execute("""SELECT 1 FROM showcase_jobs WHERE status='running'
                AND (started_at IS NULL OR started_at<=?) LIMIT 1""", (cutoff,)).fetchone()
            cutter = app.config.get('CUTOUT_PROCESSOR', vision_mask)
            installed = cutter is vision_mask and tool_available() and conn.execute("""SELECT 1 FROM showcase_jobs
                WHERE status='failed' AND json_extract(result,'$.error_code')='tool_missing'
                AND NOT coalesce(json_extract(result,'$.auto_retry'),0) LIMIT 1""").fetchone()
            if not (first_scan or dirty or expired or installed or pending(conn)):
                return False  # Idle ticks do not take a write lock or scan the inventory.
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                if first_scan or conn.execute('SELECT 1 FROM showcase_inputs_changed').fetchone():
                    discover(conn)
                    conn.execute('DELETE FROM showcase_inputs_changed')
                conn.execute("""UPDATE showcase_jobs SET status='queued',started_at=NULL WHERE status='running'
                    AND (started_at IS NULL OR started_at<=?)""", (cutoff,))
                if installed:
                    conn.execute("""UPDATE showcase_jobs SET status='queued',error=NULL,
                        result=json_set(result,'$.auto_retry',json('true')) WHERE status='failed'
                        AND json_extract(result,'$.error_code')='tool_missing'
                        AND NOT coalesce(json_extract(result,'$.auto_retry'),0)""")
                job = pending(conn)
                if job:
                    job['attempts'] += 1
                    conn.execute("UPDATE showcase_jobs SET status='running',attempts=?,started_at=? WHERE photo_id=?",
                                 (job['attempts'], time.time(), job['photo_id']))
            first_scan = False
            if job is None:
                return False
            # Each attempt publishes only while still owning its claim. A late completion
            # after lease recovery cannot overwrite a newer attempt's files or status.
            with tempfile.TemporaryDirectory(prefix='.showcase-job-', dir=folder) as directory:
                output = Path(directory)
                try:
                    status, result = produce(folder / job['photo_id'], output, job['background'], cutter)
                    error = None
                except ToolUnavailableError:
                    status, result, error = 'failed', {'error_code': 'tool_missing'}, 'Swift Vision 工具缺失；请按 README 编译，工具就绪后自动重试。'
                    if json.loads(job['result']).get('auto_retry'):
                        result['auto_retry'] = True
                        error = 'Swift Vision 工具仍无法启动；请检查编译和执行权限后手动重试。'
                except FileNotFoundError:
                    status, result, error = 'failed', {'error_code': 'file_missing'}, '展示图输入或遮罩产物缺失；请检查预览和抠图工具后重试。'
                except Exception:
                    app.logger.exception('Showcase processing failed')
                    status, result, error = 'failed', {}, '展示图处理失败；实拍和库存已保留，可以重新抠图。'
                # If this transaction fails, leave the claim for periodic lease recovery;
                # recovery must not depend on a second write during the same DB outage.
                with conn:
                    conn.execute('BEGIN IMMEDIATE')
                    if not conn.execute("SELECT 1 FROM showcase_jobs WHERE photo_id=? AND status='running' AND attempts=?",
                                        (job['photo_id'], job['attempts'])).fetchone():
                        return True
                    if status == 'ready':
                        try:
                            for kind in ('cutout', 'showcase'):
                                name = variant_name(job['photo_id'], kind)
                                (output / name).replace(folder / name)
                        except OSError:
                            app.logger.exception('Showcase publication failed')
                            status, result, error = 'failed', {}, '展示图产物保存失败；实拍和库存已保留，可以重新抠图。'
                    conn.execute('UPDATE showcase_jobs SET status=?,result=?,error=?,started_at=NULL WHERE photo_id=?',
                                 (status, json.dumps(result), error, job['photo_id']))
                    # Another worker may have consumed an edit's dirty flag while this
                    # claim was running. Rediscover only if its winning category changed.
                    owner = conn.execute('''SELECT i.category FROM items i, json_each(i.photos) p
                        WHERE p.value=? ORDER BY i.created_at,i.id LIMIT 1''', (job['photo_id'],)).fetchone()
                    if owner and background_for(owner['category']) != job['background']:
                        conn.execute('INSERT OR IGNORE INTO showcase_inputs_changed VALUES(1)')
        return True

    def available(photo_id):
        row = app.db().execute('SELECT * FROM showcase_jobs WHERE photo_id=?', (photo_id,)).fetchone()
        return bool(row and row['status'] == 'ready' and all(
            (folder / variant_name(photo_id, kind)).is_file() for kind in ('cutout', 'showcase')))

    def resolve_variant(name):
        match = VARIANT_ID.fullmatch(name)
        if not match:
            return name
        preview = match[1] + '.preview.jpg'
        return name if available(preview) else preview

    def worker():
        while True:
            try:
                if run_one():
                    continue
            except Exception:
                app.logger.exception('Showcase worker failed; retrying')
            wake.wait(2)
            wake.clear()

    app.run_showcase_job = run_one
    app.showcase_available = available
    app.resolve_showcase_variant = resolve_variant
    app.wake_showcases = wake.set
    if app.config['START_WORKERS'] and not app.testing:
        threading.Thread(target=worker, daemon=True, name='inventory-showcases').start()
