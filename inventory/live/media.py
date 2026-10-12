"""Assemble uploaded live-recording segments and check that the result can play."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import shutil
import subprocess
import uuid


class AssembleError(Exception):
    pass


@dataclass(frozen=True)
class Assembly:
    ok: bool
    duration: float | None = None
    error: str = ''
    video_relpath: str = ''


def duration_acceptable(duration, started_at, ended_at):
    """Playable and not wildly longer than the recording window.

    A one-second field check against a phone clock is recorded for device
    verification. Here the file must have a positive duration, stay under six
    hours, and not exceed the wall clock by more than five seconds.
    """
    if duration is None or isinstance(duration, bool) or not isinstance(duration, (int, float)):
        return False
    if not math.isfinite(duration) or duration <= 0 or duration > 6 * 3600:
        return False
    elapsed = _elapsed(started_at, ended_at)
    if elapsed is None or elapsed < 1:
        return True
    if duration > elapsed + 5:
        return False
    if elapsed >= 10 and duration < elapsed * 0.5:
        return False
    return True


def assemble(data_dir, plan):
    """Concatenate segments, then keep the file only when ffprobe accepts it."""
    recording_id = plan['id']
    extension = 'mp4' if plan['media_type'] == 'video/mp4' else 'webm'
    relative = f'{recording_id}/video.{extension}'
    destination = _safe(data_dir, relative)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths = [_safe(data_dir, name) for name in plan['paths']]
    produced = False
    try:
        if plan['slice_mode'] == 'A':
            _concat_bytes(paths, destination)
        else:
            _concat_ffmpeg(paths, destination)
        produced = True
        duration = probe_duration(destination)
        if plan['slice_mode'] == 'A' and init_header_count(destination) != 1:
            raise AssembleError('拼接失败：片段里出现了新的文件头，时长和片段对不上')
    except AssembleError as exc:
        _discard_attempt(destination, produced or plan['slice_mode'] != 'A')
        return Assembly(ok=False, error=str(exc)[:500])
    if not duration_acceptable(duration, plan.get('started_at'), plan.get('ended_at')):
        _discard_attempt(destination, True)
        return Assembly(ok=False, error='拼接失败：视频无法播放或时长不合理')
    destination.chmod(0o600)
    return Assembly(ok=True, duration=round(duration, 3), video_relpath=relative)


def init_header_count(path):
    """Count EBML and ftyp headers. Mode A must stay a single file after concat."""
    count = 0
    offset = 0
    with Path(path).open('rb') as handle:
        previous = b''
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            window = previous + block
            count += _count_new(window, b'\x1a\x45\xdf\xa3', len(previous), offset)
            count += _count_ftyp(window, len(previous), offset)
            offset += len(block)
            previous = window[-16:]
    return count


def probe_duration(path):
    if shutil.which('ffprobe') is None:
        raise AssembleError('拼接失败：本机没有 ffprobe')
    try:
        proc = _run(
            ['ffprobe', '-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', str(path)],
            120)
    except subprocess.TimeoutExpired as exc:
        raise AssembleError('拼接失败：处理超时') from exc
    if proc.returncode != 0:
        raise AssembleError('拼接失败：ffprobe 无法读取视频')
    try:
        payload = json.loads(proc.stdout or '{}')
    except json.JSONDecodeError as exc:
        raise AssembleError('拼接失败：ffprobe 无法读取视频') from exc
    streams = payload.get('streams') or []
    if not any(isinstance(stream, dict) and stream.get('codec_type') == 'video' for stream in streams):
        raise AssembleError('拼接失败：文件里没有视频轨')
    duration = _number((payload.get('format') or {}).get('duration'))
    if duration is None:
        for stream in streams:
            if isinstance(stream, dict) and stream.get('codec_type') == 'video':
                duration = _number(stream.get('duration'))
                if duration:
                    break
    if duration is None or duration <= 0:
        duration = _packet_duration(path)
    if duration is None or duration <= 0:
        raise AssembleError('拼接失败：视频时长无法确认')
    return duration


def _concat_bytes(paths, destination):
    partial = destination.with_name(destination.name + '.partial.' + uuid.uuid4().hex)
    try:
        with partial.open('wb') as handle:
            for path in paths:
                handle.write(path.read_bytes())
        partial.chmod(0o600)
        partial.replace(destination)
    except OSError as exc:
        raise AssembleError('拼接失败：无法写入视频文件') from exc
    finally:
        _discard(partial)


def _concat_ffmpeg(paths, destination):
    if shutil.which('ffmpeg') is None:
        raise AssembleError('拼接失败：本机没有 ffmpeg')
    listing = destination.with_name('concat-' + uuid.uuid4().hex + '.txt')
    lines = ["file '" + str(path.resolve()).replace("'", "'\\''") + "'" for path in paths]
    listing.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    listing.chmod(0o600)
    try:
        proc = _run(
            ['ffmpeg', '-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', str(listing), '-c', 'copy', str(destination)],
            180)
    except subprocess.TimeoutExpired as exc:
        raise AssembleError('拼接失败：处理超时') from exc
    finally:
        _discard(listing)
    if proc.returncode != 0 or not destination.is_file() or destination.stat().st_size <= 0:
        detail = (proc.stderr or '').strip().splitlines()
        message = detail[-1] if detail else 'ffmpeg concat 失败'
        raise AssembleError('拼接失败：' + message[:240])
    destination.chmod(0o600)


def _packet_duration(path):
    try:
        proc = _run(
            ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
             'packet=pts_time,duration_time', '-of', 'csv=p=0', str(path)],
            120)
    except subprocess.TimeoutExpired as exc:
        raise AssembleError('拼接失败：处理超时') from exc
    if proc.returncode != 0:
        return None
    last = 0.0
    for line in proc.stdout.splitlines():
        parts = line.split(',')
        pts = _number(parts[0]) or 0.0
        span = _number(parts[1]) if len(parts) > 1 else 0.0
        last = max(last, pts + (span or 0.0))
    return last or None


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _elapsed(started_at, ended_at):
    start, end = _time(started_at), _time(ended_at)
    if start is None or end is None:
        return None
    return (end - start).total_seconds()


def _time(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _safe(data_dir, relative):
    root = (Path(data_dir) / 'live-recordings').resolve()
    path = (root / relative).resolve()
    if path != root and root not in path.parents:
        raise AssembleError('拼接失败：录像路径无效')
    return path


def _run(args, timeout):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)


def _count_new(window, needle, carry, offset):
    found = 0
    start = 0
    while True:
        at = window.find(needle, start)
        if at < 0:
            return found
        if offset + at >= offset + max(0, carry - (len(needle) - 1)):
            found += 1
        start = at + 1


def _count_ftyp(window, carry, offset):
    found = 0
    start = 0
    while True:
        at = window.find(b'ftyp', start)
        if at < 4:
            if at < 0:
                return found
            start = at + 1
            continue
        size = int.from_bytes(window[at - 4:at], 'big')
        absolute = offset + at
        if size >= 8 and absolute >= offset + max(0, carry - 7):
            found += 1
        start = at + 4
    return found


def _discard_attempt(destination, remove_output):
    parent = destination.parent
    if parent.is_dir():
        for path in parent.glob(destination.name + '.partial.*'):
            _discard(path)
        for path in parent.glob('concat-*.txt'):
            _discard(path)
    if remove_output:
        _discard(destination)


def _discard(path):
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass
