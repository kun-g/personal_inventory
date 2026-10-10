"""Local, optional foreground extraction; durable jobs never gate inventory writes."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from flask import request
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from categories import TAXONOMY
from inventory.jobs import JobKind, JobResult
from inventory.db import immediate
from inventory.errors import DomainError
from inventory.models.errors import encode_failure
from web.errors import log_exception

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
    first_scan = True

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

    @app.after_request
    def notify_showcase_inputs(response):
        if (request.endpoint or '').removeprefix('agent.') in {'create_item', 'update_item', 'agent_create_item', 'commit',
                                'agent_commit_candidates', 'revert_item'} and response.status_code < 400:
            app.jobs.notify('showcase')  # Transactions have finished; the durable dirty flag survives lost wakes.
        return response

    def prepare(conn):
        nonlocal first_scan
        dirty = conn.execute('SELECT 1 FROM showcase_inputs_changed').fetchone()
        cutter = app.config.get('CUTOUT_PROCESSOR', vision_mask)
        installed = cutter is vision_mask and tool_available() and conn.execute("""SELECT 1 FROM showcase_jobs
            WHERE status='failed' AND json_extract(result,'$.error_code')='tool_missing'
            AND NOT coalesce(json_extract(result,'$.auto_retry'),0) LIMIT 1""").fetchone()
        if not (first_scan or dirty or installed):
            return
        with immediate(conn):
            if first_scan or conn.execute('SELECT 1 FROM showcase_inputs_changed').fetchone():
                discover(conn)
                conn.execute('DELETE FROM showcase_inputs_changed')
            if installed:
                conn.execute("""UPDATE showcase_jobs SET status='queued',error=NULL,
                    result=json_set(result,'$.auto_retry',json('true')) WHERE status='failed'
                    AND json_extract(result,'$.error_code')='tool_missing'
                    AND NOT coalesce(json_extract(result,'$.auto_retry'),0)""")
        first_scan = False

    def process(job):
        temporary = tempfile.TemporaryDirectory(prefix='.showcase-job-', dir=folder)
        output = Path(temporary.name)
        cutter = app.config.get('CUTOUT_PROCESSOR', vision_mask)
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
        except Exception as exc:
            log_exception(app.logger, f"Showcase processing failed job={job['photo_id']}", exc)
            status, result, error = 'failed', {}, '展示图处理失败；实拍和库存已保留，可以重新抠图。'

        def publish(conn, current):
            state, metadata, message = status, result, error
            if state == 'ready':
                try:
                    for kind in ('cutout', 'showcase'):
                        name = variant_name(job['photo_id'], kind)
                        (output / name).replace(folder / name)
                except OSError as exc:
                    log_exception(app.logger, f"Showcase publication failed job={job['photo_id']}", exc)
                    state, metadata, message = 'failed', {}, '展示图产物保存失败；实拍和库存已保留，可以重新抠图。'
            owner = conn.execute("""SELECT i.category FROM items i, json_each(i.photos) p
                WHERE p.value=? ORDER BY i.created_at,i.id LIMIT 1""", (job['photo_id'],)).fetchone()
            if owner and background_for(owner['category']) != job['background']:
                conn.execute('INSERT OR IGNORE INTO showcase_inputs_changed VALUES(1)')
            failure = encode_failure(DomainError('showcase_failed', message,
                details={'reason': metadata.get('error_code', 'processing')})) if message else None
            return {'status': state, 'result': json.dumps(metadata), 'error': failure}

        return JobResult(status=status, publish=publish, close=temporary.cleanup)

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

    def recover():
        for path in folder.glob('.showcase-job-*'):
            if path.is_dir() and not path.is_symlink():
                try:
                    shutil.rmtree(path)
                except OSError as exc:
                    log_exception(app.logger, 'Cannot clean abandoned showcase directory', exc)

    app.jobs.register(JobKind('showcase', 'showcase', process, photos=lambda job: [job['photo_id']],
        require_preview=True, prepare=prepare, recover=recover, lease_seconds=JOB_LEASE_SECONDS, priority=10))
    app.run_showcase_job = lambda: app.jobs.run_one('showcase')
    app.showcase_available = available
    app.resolve_showcase_variant = resolve_variant
    app.wake_showcases = lambda: app.jobs.notify('showcase')
