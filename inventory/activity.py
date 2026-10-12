"""Append-only JSONL logs under data/logs.

Request lines, domain events and client reports stay out of Git and out of the
inventory database. Bodies, cookies, passwords and image bytes are not stored.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import threading


RETENTION_DAYS = 30
TEXT_LIMIT = 180
_BATCH_TIMELINE_KINDS = frozenset({
    'batch.recognize.start', 'batch.recognize.end', 'batch.recognize.fail', 'batch.commit',
})
CHANNELS = ('requests', 'events', 'client')
COMPACT_PATHS = frozenset({
    '/api/live/recordings/<recording_id>/segments',
})
_LOCKS = {}
_GUARD = threading.Lock()
_PRUNED = {}
_SECRET = re.compile(
    r'(cookie|password|authorization|access[_-]?code|token|secret)\s*["\']?\s*[:=]'
    r'|set-cookie|data:image|;base64,|/9j/|iVBOR',
    re.I)
_JSON_LINE_BREAKS = str.maketrans({
    '\u0085': '\\u0085',
    '\u2028': '\\u2028',
    '\u2029': '\\u2029',
})
_ESCAPED = {
    chr(code): ('\\x%02x' % code if code < 0x100 else '\\u%04x' % code)
    for code in (
        *range(0x20), *range(0x7F, 0xA0),
        *range(0x2028, 0x202F), *range(0x2066, 0x206A),
    )
}
_UUID = re.compile(
    r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
_DROP_KEYS = frozenset({
    'password', 'cookie', 'cookies', 'authorization', 'secret', 'token',
    'body', 'frame', 'image', 'photo', 'segment', 'set-cookie', 'access_code',
})
_LABELS = {
    'live.recording.start': '开始录像',
    'live.hint': '帧提示',
    'live.capture': '抓拍',
    'live.switch': '换件',
    'live.next': '下一件',
    'live.finish_click': '结束',
    'live.segment': '片段',
    'live.recording.end': '/end',
    'live.recording.link_batch': '关联批次',
    'live.backfill.queued': '补漏任务',
    'live.backfill.fail': '补漏任务失败',
    'live.backfill.transcribe.start': '补漏任务·转写开始',
    'live.backfill.transcribe.end': '补漏任务·转写结束',
    'live.backfill.transcribe.fail': '补漏任务·转写失败',
    'live.backfill.segment.start': '补漏任务·切段开始',
    'live.backfill.segment.end': '补漏任务·切段结束',
    'live.backfill.segment.fail': '补漏任务·切段失败',
    'live.backfill.classify.start': '补漏任务·分类开始',
    'live.backfill.classify.end': '补漏任务·分类结束',
    'live.backfill.classify.fail': '补漏任务·分类失败',
    'live.backfill.write.start': '补漏任务·写入开始',
    'live.backfill.write.end': '补漏任务·写入结束',
    'live.backfill.write.fail': '补漏任务·写入失败',
    'batch.recognize.start': '批次识别开始',
    'batch.recognize.end': '批次识别结束',
    'batch.recognize.fail': '批次识别失败',
    'batch.commit': '保存入库',
    'item.recognize.start': '识别开始',
    'item.recognize.end': '识别结束',
    'item.recognize.fail': '识别失败',
    'live.record_state': '录像状态',
    'live.error': '错误',
    'page.hidden': '切到后台',
    'page.visible': '切回前台',
}


def contains_secret(text):
    return isinstance(text, str) and _SECRET.search(text) is not None


def leaks_secret(text):
    """True when the text, or the same text with whitespace folded, is a secret."""
    if contains_secret(text):
        return True
    if not isinstance(text, str):
        return False
    folded = ' '.join(text.split())
    return folded != text and contains_secret(folded)


def visible_text(value):
    """Show control and bidi characters as ASCII escapes. Terminals must not execute them."""
    if not isinstance(value, str):
        value = '' if value is None else str(value)
    return ''.join(_ESCAPED.get(char, char) for char in value)


def parse_time(value):
    return _parse_time(value)


def event(data_dir, kind, **fields):
    """Record one domain event. Logging never interrupts the caller."""
    try:
        if data_dir is None or not isinstance(kind, str):
            return
        record = {'kind': kind}
        for key, value in fields.items():
            kept, ok = _scrub(value, key)
            if ok:
                record[key] = kept
        append(data_dir, 'events', record)
    except Exception:
        return


def append(data_dir, channel, record, *, moment=None):
    if channel not in CHANNELS:
        raise ValueError('未知日志通道')
    if not isinstance(record, dict):
        raise ValueError('日志必须是对象')
    moment = _aware(moment or datetime.now().astimezone())
    payload = dict(record)
    payload.setdefault('time', _iso(moment))
    line = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), default=_reject)
    line = line.translate(_JSON_LINE_BREAKS)
    if _SECRET.search(line):
        raise ValueError('日志含有不能保留的内容')
    directory = _directory(data_dir)
    path = directory / f'{channel}-{moment.astimezone().date().isoformat()}.jsonl'
    lock = _lock(directory)
    with lock:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.stat().st_mode & 0o077:
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
        created = not path.exists()
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            if created:
                os.chmod(path, 0o600)
            os.write(fd, (line + '\n').encode('utf-8'))
        finally:
            os.close(fd)
        if _due(directory, moment.astimezone().date()):
            _prune_locked(directory, moment.astimezone().date())
    return path


def render_timeline(data_dir, *, recording_id=None, since=None):
    """Merge the three logs into local-time lines."""
    earliest = _parse_time(since, local=True) if since else None
    if since and earliest is None:
        raise ValueError('起始时间无效')
    records = list(_read(data_dir))
    linked = _linked_batches(records, recording_id) if recording_id else set()
    rows = []
    for ordinal, record in enumerate(records):
        if recording_id and not _on_recording(record, recording_id, linked):
            continue
        when = _order_time(record)
        if when is None:
            continue
        if earliest is not None and when < earliest:
            continue
        rows.append((when, ordinal, record))
    rows.sort(key=lambda item: (item[0], item[1]))
    lines = [_format(when, record) for when, _ordinal, record in rows]
    return '\n'.join(lines) + ('\n' if lines else '')


def _linked_batches(records, recording_id):
    found = set()
    for record in records:
        if record.get('kind') != 'live.recording.link_batch' or record.get('recording_id') != recording_id:
            continue
        batch_id = record.get('batch_id')
        if isinstance(batch_id, str) and batch_id:
            found.add(batch_id)
    return found


def _on_recording(record, recording_id, linked):
    if record.get('recording_id') == recording_id:
        return True
    return record.get('kind') in _BATCH_TIMELINE_KINDS and record.get('batch_id') in linked


def _order_time(record):
    """Server receipt order when the client also sent its own clock."""
    received = _parse_time(record.get('received_at')) if record.get('received_at') else None
    return received or _parse_time(record.get('time'))


def _format(when, record):
    shown = _parse_time(record.get('time')) or when
    local = shown.astimezone()
    stamp = local.strftime('%Y-%m-%d %H:%M:%S') + f'.{local.microsecond // 1000:03d}'
    received = _parse_time(record.get('received_at')) if record.get('received_at') else None
    if received is not None and abs((received - shown).total_seconds()) >= 1:
        received_local = received.astimezone()
        received_stamp = received_local.strftime('%H:%M:%S') + f'.{received_local.microsecond // 1000:03d}'
        stamp = f'{stamp} 收到{received_stamp}'
    if record.get('method') and record.get('path'):
        label = '请求'
        detail = f"{record['method']} {record['path']} {record.get('status', '')} {record.get('ms', '')}ms"
    else:
        kind = record.get('kind') or ''
        label = _LABELS.get(kind, kind or '事件')
        detail = _detail(kind, record)
    if record.get('recording_id'):
        detail = f"{detail} {record['recording_id']}".strip()
    return visible_text(f'{stamp}  {label}  {detail}'.rstrip())


def _detail(kind, record):
    if kind == 'live.recording.start':
        return str(record.get('slice_mode') or '')
    if kind == 'live.hint':
        parts = [record.get('name') or '', f"same_item={bool(record.get('same_item'))}",
                 f"抓拍建议={bool(record.get('captured'))}"]
        if record.get('ms') is not None:
            parts.append(f"{record['ms']}ms")
        return ' '.join(part for part in parts if part)
    if kind in ('live.capture', 'live.switch', 'item.recognize.end'):
        return str(record.get('name') or '')
    if kind == 'live.segment':
        lag = record.get('lag_seconds')
        lag_text = f'滞后 {lag}s' if isinstance(lag, (int, float)) else ''
        return ' '.join(part for part in (f"#{record.get('sequence')}", f"{record.get('bytes', '')}B", lag_text) if part)
    if kind == 'live.recording.end':
        return ' '.join(part for part in (str(record.get('status') or ''), str(record.get('error') or '')) if part)
    if kind == 'live.recording.link_batch':
        return str(record.get('batch_id') or '')
    if kind == 'live.record_state':
        pending = record.get('pending')
        backlog = f'积压 {pending} 段' if isinstance(pending, int) else ''
        return ' '.join(part for part in (str(record.get('status') or ''), backlog) if part)
    if kind in ('live.error',):
        return str(record.get('message') or '')
    if kind in ('batch.recognize.end', 'batch.commit', 'live.backfill.write.end'):
        count = record.get('candidates', record.get('saved', record.get('count')))
        return '' if count is None else str(count)
    if str(kind).endswith('.fail') or kind == 'live.backfill.fail':
        return str(record.get('error') or '')
    return ''


def _read(data_dir):
    directory = Path(data_dir) / 'logs'
    if not directory.is_dir():
        return
    moment = datetime.now().astimezone()
    lock = _lock(directory)
    with lock:
        if _due(directory, moment.date()):
            _prune_locked(directory, moment.date())
        paths = sorted(path for path in directory.glob('*.jsonl') if _channel_day(path.name))
    for path in paths:
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            continue
        for line in text.splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def _directory(data_dir):
    root = Path(data_dir).resolve()
    directory = (root / 'logs').resolve()
    if root != directory.parent:
        raise ValueError('日志目录无效')
    return directory


def _due(directory, today):
    key = str(directory)
    if _PRUNED.get(key) == today:
        return False
    _PRUNED[key] = today
    return True


def _prune_locked(directory, today):
    if not directory.is_dir():
        return
    for path in directory.glob('*.jsonl'):
        parsed = _channel_day(path.name)
        if parsed is None:
            continue
        _channel, day = parsed
        if (today - day).days >= RETENTION_DAYS:
            path.unlink(missing_ok=True)


def _channel_day(name):
    channel, separator, day = name.partition('-')
    if separator != '-' or not day.endswith('.jsonl'):
        return None
    if channel not in CHANNELS:
        return None
    try:
        return channel, datetime.strptime(day[:-len('.jsonl')], '%Y-%m-%d').date()
    except ValueError:
        return None


def _lock(directory):
    key = str(directory)
    with _GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _aware(moment):
    if moment.tzinfo is None:
        return moment.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return moment


def _iso(moment):
    return _aware(moment).astimezone().isoformat(timespec='milliseconds')


def _parse_time(value, *, local=False):
    if not isinstance(value, str) or not value or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # Client clocks stay UTC when the offset was omitted. --since is typed
        # as server-local time, matching the timeline help text.
        if local:
            return parsed.astimezone()
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _scrub(value, key=''):
    if not isinstance(key, str) or key.lower() in _DROP_KEYS:
        return None, False
    if isinstance(value, str):
        if _SECRET.search(value):
            return None, False
        if len(value) > TEXT_LIMIT:
            value = value[:TEXT_LIMIT]
        return value, True
    if value is None or isinstance(value, bool):
        return value, True
    if isinstance(value, int):
        return value, True
    if isinstance(value, float):
        if value != value or value in (float('inf'), float('-inf')):
            return None, False
        return value, True
    return None, False


def _reject(value):
    raise TypeError(type(value).__name__)


def path_template(rule, path):
    if isinstance(rule, str) and rule:
        return rule.split('?', 1)[0]
    text = path.split('?', 1)[0] if isinstance(path, str) else ''
    return _UUID.sub('<id>', text)


def compact_request(path):
    return path in COMPACT_PATHS
