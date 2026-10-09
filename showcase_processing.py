"""Local, optional foreground extraction; durable jobs never gate inventory writes."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from categories import TAXONOMY

PHOTO_ID = re.compile(r'[0-9a-f]{64}\.preview\.jpg\Z')
VARIANT_ID = re.compile(r'([0-9a-f]{64})\.(cutout\.webp|showcase\.jpg)\Z')
DARK = {'电子元器件', '开发板与模块', '电子工具与耗材', '数码设备', '电脑与配件', '家电'}
WARM = {'书籍与资料', '衣物', '配饰'}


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
    binary = Path(os.environ.get('INVENTORY_CUTOUT_TOOL', Path(__file__).parent / 'scripts/cutout/bin/cutout')).resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise FileNotFoundError('Swift Vision 工具不可用；请按 README 编译并配置 INVENTORY_CUTOUT_TOOL')
    result = subprocess.run([str(binary), str(preview), str(output)], capture_output=True,
                            timeout=60, check=True)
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
    with app.app_context():
        app.db().execute('''CREATE TABLE IF NOT EXISTS showcase_jobs(
            photo_id TEXT PRIMARY KEY, status TEXT NOT NULL, background TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, error TEXT, result TEXT NOT NULL DEFAULT '{}')''')
        app.db().execute("UPDATE showcase_jobs SET status='queued' WHERE status='running'")
        app.db().commit()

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

    def run_one():
        with app.app_context():
            conn = app.db()
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                discover(conn)
                # Legacy previews can exist without a photo_jobs row. Queued/failed previews
                # stay pending here, and become eligible automatically once repaired.
                job = next((dict(r) for r in conn.execute(
                    "SELECT * FROM showcase_jobs WHERE status='queued' ORDER BY rowid")
                    if (folder / r['photo_id']).is_file()), None)
                if job is None:
                    return False
                conn.execute("UPDATE showcase_jobs SET status='running',attempts=attempts+1 WHERE photo_id=?",
                             (job['photo_id'],))
            try:
                status, result = produce(folder / job['photo_id'], folder, job['background'],
                                         app.config.get('CUTOUT_PROCESSOR', vision_mask))
                error = None
            except FileNotFoundError:
                status, result, error = 'failed', {}, 'Swift Vision 工具或输入不可用；请检查预览及 README 编译配置后重试。'
            except Exception:
                app.logger.exception('Showcase processing failed')
                status, result, error = 'failed', {}, '展示图处理失败；实拍和库存已保留，可以重新抠图。'
            try:
                with conn:
                    conn.execute('UPDATE showcase_jobs SET status=?,result=?,error=? WHERE photo_id=?',
                                 (status, json.dumps(result), error, job['photo_id']))
            except Exception:
                # Keep this job recoverable if a transient completion write fails.
                with conn:
                    conn.execute("UPDATE showcase_jobs SET status='queued' WHERE photo_id=?", (job['photo_id'],))
                raise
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
    if not app.testing:
        threading.Thread(target=worker, daemon=True, name='inventory-showcases').start()
