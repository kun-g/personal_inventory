"""Live recording sessions: segment receipts, assembly bookkeeping and retention."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.errors import DomainError
from inventory.values import identifier, now

MAX_SEGMENT_BYTES = 10 * 1024 * 1024
MAX_SEGMENTS = 20000
RETENTION_DAYS = 30
ABANDON_HOURS = 24
# Classify is step 3. A batch linked after that snapshot has to be aligned again.
BACKFILL_CAPTURE_PROGRESS = 3
RECORDING_MISSING = '录像不存在'
_BACKFILL_STAGE_PROGRESS = {'transcribe': 1, 'segment': 2, 'classify': BACKFILL_CAPTURE_PROGRESS}
SLICE_MODES = ('A', 'B')
MEDIA_TYPES = {'video/webm': 'webm', 'video/mp4': 'mp4'}
STATUSES = {
    'recording': '录制中',
    'awaiting_segments': '等待补传',
    'ready': '已上传',
    'concat_failed': '拼接失败',
    'abandoned': '已放弃',
    'deleted': '已删除',
}


def media_family(value):
    if not isinstance(value, str):
        return ''
    base = value.split(';', 1)[0].strip().lower()
    return base if base in MEDIA_TYPES else ''


def sniff_media(data):
    if data[:4] == b'\x1a\x45\xdf\xa3':
        return 'video/webm'
    if len(data) >= 12 and data[4:8] == b'ftyp':
        return 'video/mp4'
    return ''


class StartRecording(Command):
    fields = frozenset({'id', 'slice_mode', 'started_at'})
    kind = 'live.recording.start'
    required_operation = False
    receipted = False
    uuid_target = True

    def _execute(self, ctx):
        mode = self.payload.get('slice_mode') or 'A'
        if mode not in SLICE_MODES:
            raise DomainError('invalid', '切片方式无效')
        started = _client_time(self.payload.get('started_at')) or now()
        existing = _find(ctx.conn, self.target)
        if existing is not None:
            if existing['slice_mode'] != mode:
                raise DomainError('invalid_state', '这次录像已经用另一种切片方式开始了')
            return operations.Result(public(ctx.conn, existing), status=200)
        stamp = now()
        ctx.conn.execute(
            '''INSERT INTO live_recordings(id,status,slice_mode,started_at,error,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)''',
            (self.target, 'recording', mode, started, '', stamp, stamp))
        ctx.record_event('live.recording.start', recording_id=self.target,
                         slice_mode=mode, time=started)
        return operations.Result(public(ctx.conn, _get(ctx.conn, self.target)), status=201)


class AcceptSegment(Command):
    fields = frozenset({'sequence', 'sha256', 'byte_size', 'content_type', 'stored_name'})
    kind = 'live.recording.segment'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        recording_id = identifier(self.target)
        sequence = self.payload.get('sequence')
        digest = self.payload.get('sha256')
        size = self.payload.get('byte_size')
        family = media_family(self.payload.get('content_type'))
        stored_name = self.payload.get('stored_name')
        if type(sequence) is not int or isinstance(sequence, bool) or not 1 <= sequence <= MAX_SEGMENTS:
            raise DomainError('invalid', '片段序号无效')
        if not isinstance(digest, str) or len(digest) != 64 or any(char not in '0123456789abcdef' for char in digest):
            raise DomainError('invalid', '片段校验无效')
        if type(size) is not int or isinstance(size, bool) or not 1 <= size <= MAX_SEGMENT_BYTES:
            raise DomainError('invalid', '片段大小无效')
        if not family:
            raise DomainError('invalid', '无法识别视频格式')
        expected = f'{recording_id}/segments/{sequence:06d}.{MEDIA_TYPES[family]}'
        if stored_name != expected:
            raise DomainError('invalid', '片段路径无效')
        row = _get(ctx.conn, recording_id)
        if row['status'] in ('ready', 'deleted'):
            raise DomainError('invalid_state', '这次录像已经结束，不能再接收片段')
        if row['slice_mode'] == 'B':
            _require_file_header(ctx, stored_name, family)
        previous = ctx.conn.execute(
            'SELECT sha256,content_type FROM live_recording_segments WHERE recording_id=? AND sequence=?',
            (recording_id, sequence)).fetchone()
        if previous is not None:
            if previous['sha256'] != digest:
                raise DomainError('invalid_state', '这一段的内容和已收到的不同')
            return public(ctx.conn, row)
        siblings = ctx.conn.execute(
            'SELECT content_type FROM live_recording_segments WHERE recording_id=? ORDER BY sequence LIMIT 1',
            (recording_id,)).fetchone()
        if siblings is not None and siblings['content_type'] != family:
            raise DomainError('invalid', '同一段录像的片段格式必须一致')
        if row['slice_mode'] == 'A' and sequence == 1:
            _require_file_header(ctx, stored_name, family)
        if row['slice_mode'] == 'A' and sequence > 1:
            _reject_new_header(ctx, stored_name)
        _require_hash(ctx, stored_name, digest, size)
        received = now()
        ctx.conn.execute(
            '''INSERT INTO live_recording_segments(
                 recording_id,sequence,byte_size,sha256,content_type,stored_name,received_at)
               VALUES(?,?,?,?,?,?,?)''',
            (recording_id, sequence, size, digest, family, stored_name, received))
        lag = _lag(row['started_at'], received)
        fields = dict(recording_id=recording_id, sequence=sequence, bytes=size)
        if lag is not None:
            fields['lag_seconds'] = lag
        ctx.record_event('live.segment', **fields)
        if row['status'] == 'abandoned':
            # The old deletion clock belonged to the abandoned attempt. Review
            # completion starts a fresh 30-day period.
            ctx.conn.execute(
                '''UPDATE live_recordings
                   SET status='recording', error='', reviewed_at=NULL, purge_after=NULL, updated_at=?
                   WHERE id=?''',
                (now(), recording_id))
        elif row['status'] != 'recording':
            ctx.conn.execute(
                "UPDATE live_recordings SET status='recording', error='', updated_at=? WHERE id=?",
                (now(), recording_id))
        return public(ctx.conn, _get(ctx.conn, recording_id))


class PlanFinish(Command):
    fields = frozenset({'segment_count', 'incomplete'})
    kind = 'live.recording.plan_finish'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        recording_id = identifier(self.target)
        count = self.payload.get('segment_count')
        if type(count) is not int or isinstance(count, bool) or not 1 <= count <= MAX_SEGMENTS:
            raise DomainError('invalid', '片段数量无效')
        row = _get(ctx.conn, recording_id)
        if row['status'] == 'deleted':
            raise DomainError('invalid_state', '这段录像已经删除')
        if row['status'] == 'ready':
            return public(ctx.conn, row)
        segments = _segment_rows(ctx.conn, recording_id)
        received = {segment['sequence'] for segment in segments}
        if any(sequence > count for sequence in received):
            raise DomainError('invalid', '片段序号超过了结束时声明的数量')
        ended = now()
        missing = [sequence for sequence in range(1, count + 1) if sequence not in received]
        if self.payload.get('incomplete') is True:
            ctx.conn.execute(
                '''UPDATE live_recordings
                   SET status='concat_failed', segment_count=?, ended_at=?, video_relpath=NULL,
                       duration_seconds=NULL, error=?, updated_at=?
                   WHERE id=? AND status!='ready' ''',
                (count, ended, '有片段超过 10 MB，已留在本机，成片不会生成', ended, recording_id))
            return public(ctx.conn, _get(ctx.conn, recording_id))
        if row['status'] in ('ready', 'concat_failed') and row['segment_count'] == count and not missing:
            return public(ctx.conn, row)
        if missing:
            ctx.conn.execute(
                '''UPDATE live_recordings
                   SET status='awaiting_segments', segment_count=?, ended_at=?, error='', updated_at=?
                   WHERE id=?''',
                (count, ended, ended, recording_id))
            return public(ctx.conn, _get(ctx.conn, recording_id))
        ctx.conn.execute(
            'UPDATE live_recordings SET segment_count=?, ended_at=?, updated_at=? WHERE id=?',
            (count, ended, ended, recording_id))
        fresh = _get(ctx.conn, recording_id)
        ordered = sorted(segments, key=lambda segment: segment['sequence'])
        view = public(ctx.conn, fresh)
        view.update(assemble=True, digest=_digest(ordered), paths=[segment['stored_name'] for segment in ordered],
                    media_type=ordered[0]['content_type'], started_at=fresh['started_at'], ended_at=ended,
                    slice_mode=fresh['slice_mode'])
        return view


class StoreAssembly(Command):
    fields = frozenset({'segment_count', 'digest', 'ok', 'duration_seconds', 'error', 'video_relpath'})
    kind = 'live.recording.assemble'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        recording_id = identifier(self.target)
        count = self.payload.get('segment_count')
        row = _get(ctx.conn, recording_id)
        if row['status'] == 'deleted':
            raise DomainError('invalid_state', '这段录像已经删除')
        if row['status'] == 'ready' and row['video_relpath']:
            _queue_backfill(ctx, recording_id)
            return public(ctx.conn, _get(ctx.conn, recording_id))
        segments = _segment_rows(ctx.conn, recording_id)
        ordered = sorted(segments, key=lambda segment: segment['sequence'])
        received = [segment['sequence'] for segment in ordered]
        relative = self.payload.get('video_relpath')
        path_ok = isinstance(relative, str) and relative.startswith(f'{recording_id}/video.')
        if received != list(range(1, count + 1)) or _digest(ordered) != self.payload.get('digest'):
            return {**public(ctx.conn, row), 'stale': True}
        stamp = now()
        if self.payload.get('ok') is True and path_ok:
            ctx.conn.execute(
                '''UPDATE live_recordings
                   SET status='ready', video_relpath=?, duration_seconds=?, error='', updated_at=?
                   WHERE id=?''',
                (self.payload['video_relpath'], self.payload.get('duration_seconds'), stamp, recording_id))
        else:
            message = self.payload.get('error') if isinstance(self.payload.get('error'), str) else ''
            ctx.conn.execute(
                '''UPDATE live_recordings
                   SET status='concat_failed', video_relpath=NULL, duration_seconds=NULL, error=?, updated_at=?
                   WHERE id=?''',
                ((message or '拼接失败')[:500], stamp, recording_id))
        fresh = _get(ctx.conn, recording_id)
        if fresh['status'] == 'ready':
            _queue_backfill(ctx, recording_id)
            fresh = _get(ctx.conn, recording_id)
        return public(ctx.conn, fresh)


class LinkBatch(Command):
    fields = frozenset({'batch_id', 'captures'})
    kind = 'live.recording.link_batch'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        recording_id = identifier(self.target)
        batch_id = self.payload.get('batch_id')
        try:
            batch_id = identifier(batch_id)
        except DomainError:
            raise DomainError('invalid', '批次编号无效') from None
        row = _get(ctx.conn, recording_id)
        if row['status'] == 'deleted':
            raise DomainError('invalid_state', '这段录像已经删除')
        batch = ctx.conn.execute('SELECT id FROM batches WHERE id=?', (batch_id,)).fetchone()
        if batch is None:
            raise DomainError('not_found', '批次不存在')
        # A recording can keep several live batches. The first one stays in
        # batch_id; later ones only extend the link list. Backfill still waits
        # until the video is ready.
        linked = _linked_batch_ids(ctx.conn, row)
        stamp = now()
        if batch_id not in linked:
            ctx.conn.execute(
                '''INSERT INTO live_recording_batches(recording_id, batch_id, linked_at)
                   VALUES(?,?,?)''',
                (recording_id, batch_id, stamp))
        if not row['batch_id']:
            ctx.conn.execute(
                'UPDATE live_recordings SET batch_id=?, updated_at=? WHERE id=?',
                (batch_id, stamp, recording_id))
        else:
            ctx.conn.execute(
                'UPDATE live_recordings SET updated_at=? WHERE id=?',
                (stamp, recording_id))
        if 'captures' in self.payload:
            _merge_captures(ctx, recording_id, self.payload.get('captures'), batch_id)
        ctx.record_event('live.recording.link_batch', recording_id=recording_id, batch_id=batch_id)
        _queue_backfill(ctx, recording_id)
        return public(ctx.conn, _get(ctx.conn, recording_id))


class PurgeRecordings(Command):
    """Start the 30-day clock when a linked batch is fully saved, then delete due files."""

    fields = frozenset()
    kind = 'live.recording.purge'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        marked = _mark_reviewed(ctx.conn)
        _abandon_stale(ctx.conn)
        removed = []
        clock = _parse_time(now())
        rows = ctx.conn.execute(
            '''SELECT * FROM live_recordings
               WHERE reviewed_at IS NOT NULL AND purge_after IS NOT NULL
                 AND status IN ('ready', 'concat_failed', 'awaiting_segments', 'abandoned')''')
        for row in rows:
            due = _parse_time(row['purge_after'])
            if due is None or clock is None or due > clock or _backfill_busy(ctx.conn, row['id']):
                continue
            segments = _segment_rows(ctx.conn, row['id'])
            paths = [segment['stored_name'] for segment in segments]
            if row['video_relpath']:
                paths.append(row['video_relpath'])
            removed.append({'id': row['id'], 'batch_id': row['batch_id'], 'paths': paths})
        return {'marked': marked, 'removed': removed}


class ConfirmPurge(Command):
    """Mark recordings deleted only after their files have been removed."""

    fields = frozenset({'ids'})
    kind = 'live.recording.purge_commit'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        ids = self.payload.get('ids')
        if not isinstance(ids, list):
            raise DomainError('invalid', '待确认的录像无效')
        clock = _parse_time(now())
        confirmed = []
        for value in ids:
            recording_id = identifier(value)
            row = _find(ctx.conn, recording_id)
            if row is None or row['status'] not in ('ready', 'concat_failed', 'awaiting_segments', 'abandoned'):
                continue
            due = _parse_time(row['purge_after'])
            if row['reviewed_at'] is None or due is None or clock is None or due > clock or _backfill_busy(ctx.conn, recording_id):
                continue
            ctx.conn.execute('DELETE FROM live_recording_segments WHERE recording_id=?', (recording_id,))
            ctx.conn.execute(
                '''UPDATE live_recordings
                   SET status='deleted', video_relpath=NULL, error='', updated_at=?
                   WHERE id=?''',
                (now(), recording_id))
            confirmed.append(recording_id)
        return {'confirmed': confirmed}


class RetryBackfill(Command):
    """Queue a failed recording-backfill job again. A job that is not failed stays as it is."""

    fields = frozenset()
    kind = 'live.recording.backfill_retry'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        recording_id = identifier(self.target)
        row = _get(ctx.conn, recording_id)
        if row['status'] == 'deleted':
            raise DomainError('invalid_state', '这段录像已经删除')
        job = ctx.conn.execute('SELECT status FROM live_backfill_jobs WHERE id=?', (recording_id,)).fetchone()
        if job is None:
            raise DomainError('not_found', '还没有录像整理任务')
        if job['status'] != 'failed':
            return public(ctx.conn, row)
        ctx.conn.execute(
            '''UPDATE live_backfill_jobs
               SET status='queued', attempts=0, retry_at=NULL, error=NULL, progress=0, updated_at=?
               WHERE id=? AND status='failed' ''',
            (now(), recording_id))
        ctx._notify('backfill')
        return operations.Result(public(ctx.conn, _get(ctx.conn, recording_id)), status=202)


def public(conn, row):
    received = [segment['sequence'] for segment in _segment_rows(conn, row['id'])]
    total = row['segment_count']
    missing = []
    if isinstance(total, int) and total > 0:
        have = set(received)
        missing = [sequence for sequence in range(1, total + 1) if sequence not in have]
    duration = row['duration_seconds']
    return {
        'id': row['id'],
        'status': row['status'],
        'status_label': STATUSES.get(row['status'], row['status']),
        'slice_mode': row['slice_mode'],
        'segment_count': total,
        'received': received,
        'missing': missing,
        'started_at': row['started_at'],
        'ended_at': row['ended_at'],
        'duration_seconds': duration,
        'batch_id': row['batch_id'],
        'batch_ids': _linked_batch_ids(conn, row),
        'video_ready': row['status'] == 'ready' and bool(row['video_relpath']),
        'error': row['error'] or '',
        'backfill': _backfill_view(conn, row['id']),
    }


def load(conn, recording_id):
    return public(conn, _get(conn, identifier(recording_id)))


def discard_files(data_dir, removed):
    """Log every file that will be deleted, fsync that log, then delete the files."""
    root = (Path(data_dir) / 'live-recordings').resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_path = root / 'purge.log'
    stamp = now()
    planned = []
    for record in removed:
        folder = _recording_dir(data_dir, record.get('id'))
        if folder is None:
            continue
        files = sorted(path for path in folder.rglob('*') if path.is_file()) if folder.is_dir() else []
        planned.append((folder, record.get('id'), record.get('batch_id') or '', files))
    lines = []
    for _folder, recording_id, batch_id, files in planned:
        if not files:
            lines.append(f'{stamp}\t{recording_id}\tbatch={batch_id}\t(no files)\n')
        for path in files:
            lines.append(f'{stamp}\t{recording_id}\tbatch={batch_id}\t{path.relative_to(root).as_posix()}\n')
    if lines:
        with log_path.open('a', encoding='utf-8') as handle:
            handle.writelines(lines)
            handle.flush()
            os.fsync(handle.fileno())
        log_path.chmod(0o600)
    for folder, _recording_id, _batch_id, files in planned:
        for path in files:
            path.unlink(missing_ok=True)
        if folder.is_dir():
            for child in sorted(folder.rglob('*'), reverse=True):
                if child.is_dir():
                    child.rmdir()
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
    return len(lines)


def _abandon_stale(conn):
    """Give up when a recording or a paused upload has had no segment for a day."""
    clock = _parse_time(now())
    if clock is None:
        return
    limit = timedelta(hours=ABANDON_HOURS)
    rows = conn.execute(
        "SELECT * FROM live_recordings WHERE status IN ('recording', 'awaiting_segments')")
    for row in rows:
        latest = conn.execute(
            'SELECT MAX(received_at) AS received_at FROM live_recording_segments WHERE recording_id=?',
            (row['id'],)).fetchone()
        activity = latest['received_at'] if latest and latest['received_at'] else (row['updated_at'] or row['created_at'])
        seen = _parse_time(activity)
        if seen is None or clock - seen < limit:
            continue
        stamp = now()
        message = f'超过 {ABANDON_HOURS} 小时没有新片段'
        if row['purge_after']:
            conn.execute(
                '''UPDATE live_recordings
                   SET status='abandoned', ended_at=?, error=?, updated_at=?
                   WHERE id=? AND status=?''',
                (stamp, message, stamp, row['id'], row['status']))
        else:
            purge_after = (clock + timedelta(days=RETENTION_DAYS)).isoformat()
            conn.execute(
                '''UPDATE live_recordings
                   SET status='abandoned', ended_at=?, error=?, reviewed_at=?, purge_after=?, updated_at=?
                   WHERE id=? AND status=?''',
                (stamp, message, stamp, purge_after, stamp, row['id'], row['status']))


def _mark_reviewed(conn):
    marked = 0
    rows = conn.execute(
        '''SELECT * FROM live_recordings
           WHERE status != 'deleted'
             AND (batch_id IS NOT NULL
                  OR id IN (SELECT recording_id FROM live_recording_batches))''')
    for row in rows:
        batch_ids = _linked_batch_ids(conn, row)
        if not batch_ids:
            continue
        stamps = []
        waiting = False
        for batch_id in batch_ids:
            stamp = _batch_saved_stamp(conn, batch_id)
            if stamp is None:
                waiting = True
                break
            stamps.append(stamp)
        if waiting:
            # A ready recording only starts the clock after every linked batch is
            # reviewed. A batch linked after the clock started has to clear it.
            # Abandoned recordings keep the deadline they already have.
            if row['status'] == 'ready' and (row['reviewed_at'] or row['purge_after']):
                conn.execute(
                    'UPDATE live_recordings SET reviewed_at=NULL, purge_after=NULL, updated_at=? WHERE id=?',
                    (now(), row['id']))
                marked += 1
            continue
        parsed = []
        for stamp in stamps:
            moment = _parse_time(stamp)
            if moment is None:
                parsed = []
                break
            parsed.append((moment, stamp))
        if not parsed:
            continue
        decision, anchor = _retention_decision(conn, row, max(parsed)[1])
        if decision == 'keep':
            continue
        if decision == 'clear':
            if row['reviewed_at'] is None and not row['purge_after']:
                continue
            conn.execute(
                'UPDATE live_recordings SET reviewed_at=NULL, purge_after=NULL, updated_at=? WHERE id=?',
                (now(), row['id']))
            marked += 1
            continue
        reviewed = _parse_time(anchor)
        if reviewed is None:
            continue
        purge_after = (reviewed + timedelta(days=RETENTION_DAYS)).isoformat()
        if row['reviewed_at'] == anchor and row['purge_after'] == purge_after:
            continue
        conn.execute(
            'UPDATE live_recordings SET reviewed_at=?, purge_after=?, updated_at=? WHERE id=?',
            (anchor, purge_after, now(), row['id']))
        marked += 1
    return marked


def record_backfill_stage(conn, job, stage, phase):
    """Persist one finished organize step. A stale attempt cannot move the current row."""
    step = _BACKFILL_STAGE_PROGRESS.get(stage) if phase == 'end' else None
    if step is None:
        return
    conn.execute(
        '''UPDATE live_backfill_jobs SET progress=?, updated_at=?
           WHERE id=? AND status='running' AND attempts=?''',
        (step, now(), job['id'], job.get('attempts')))


def _preserved_seed(conn, recording_id):
    """Keep the last supplement ids across a requeue.

    The public batch list is cleared so a queued job does not look finished.
    Whether a batch is still untouched is stored on the batch itself.
    """
    row = conn.execute('SELECT result FROM live_backfill_jobs WHERE id=?', (recording_id,)).fetchone()
    try:
        payload = json.loads(row['result'] or '{}') if row else {}
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    ids = payload.get('batch_ids')
    if not isinstance(ids, list):
        ids = payload.get('prior_batch_ids')
    kept = {
        'prior_batch_ids': [item for item in ids if isinstance(item, str)] if isinstance(ids, list) else [],
    }
    return json.dumps(kept, ensure_ascii=False)


class PublishBackfillSeeds(Command):
    """Write supplement batches, their fingerprints, and batch_ids in one transaction."""

    fields = frozenset({'attempts', 'groups', 'prior_ids', 'note', 'found_count'})
    kind = 'live.backfill.publish'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        from inventory.batches.service import note_kept_seed, retire_seed, write_seed
        recording_id = identifier(self.target)
        attempts = self.payload.get('attempts')
        if type(attempts) is not int:
            raise DomainError('invalid', '整理尝试无效')
        job = ctx.conn.execute(
            'SELECT status, attempts FROM live_backfill_jobs WHERE id=?', (recording_id,)).fetchone()
        if job is None or job['status'] != 'running' or job['attempts'] != attempts:
            raise DomainError('invalid_state', '整理任务已经由新的尝试接手')
        groups = self.payload.get('groups')
        if not isinstance(groups, list):
            raise DomainError('invalid', '整理结果无效')
        batch_ids = []
        for group in groups:
            if not isinstance(group, dict):
                raise DomainError('invalid', '整理结果无效')
            outcome = write_seed(ctx, group)
            batch_id = outcome.get('id')
            if isinstance(batch_id, str):
                batch_ids.append(batch_id)
        prior = self.payload.get('prior_ids')
        if not isinstance(prior, list):
            prior = []
        note = self.payload.get('note') or ''
        for old in prior:
            if not isinstance(old, str) or old in batch_ids:
                continue
            retired = retire_seed(ctx, old)
            if retired.get('retired') or retired.get('reason') == 'missing':
                continue
            if retired.get('reason') == 'saved':
                note_kept_seed(ctx, old, note)
            batch_ids.append(old)
        found = self.payload.get('found_count')
        if type(found) is not int:
            found = 0
        result = json.dumps({'batch_ids': batch_ids}, ensure_ascii=False)
        updated = ctx.conn.execute(
            '''UPDATE live_backfill_jobs
               SET result=?, found_count=?, progress=?, updated_at=?
               WHERE id=? AND status='running' AND attempts=?''',
            (result, found, 4, now(), recording_id, attempts))
        if updated.rowcount == 0:
            raise DomainError('invalid_state', '整理任务已经由新的尝试接手')
        return {'batch_ids': batch_ids}


def _queue_backfill(ctx, recording_id):
    """Queue alignment once the video and a live batch both exist.

    A job that is still queued, or still extracting, will read the captures
    when it reaches the write step. A job that has already passed that point
    has to run again, or a batch linked afterwards never enters alignment.
    """
    row = _get(ctx.conn, recording_id)
    if row['status'] != 'ready' or not row['video_relpath'] or not row['batch_id']:
        return
    existing = ctx.conn.execute(
        'SELECT status, progress FROM live_backfill_jobs WHERE id=?', (recording_id,)).fetchone()
    stamp = now()
    if existing is None:
        ctx.conn.execute(
            '''INSERT INTO live_backfill_jobs(id,status,attempts,progress,found_count,result,created_at,updated_at)
               VALUES(?,?,0,0,0,'{}',?,?)''',
            (recording_id, 'queued', stamp, stamp))
    else:
        progress = existing['progress'] or 0
        if existing['status'] in ('queued', 'retrying'):
            return
        if existing['status'] == 'running' and progress < BACKFILL_CAPTURE_PROGRESS:
            return
        updated = ctx.conn.execute(
            '''UPDATE live_backfill_jobs
               SET status='queued', attempts=0, retry_at=NULL, error=NULL, progress=0,
                   found_count=0, result=?, started_at=NULL, updated_at=?
               WHERE id=? AND (status IN ('ready', 'failed')
                    OR (status='running' AND progress>=?))''',
            (_preserved_seed(ctx.conn, recording_id), stamp, recording_id, BACKFILL_CAPTURE_PROGRESS))
        if updated.rowcount == 0:
            return
    ctx._notify('backfill')
    ctx.record_event('live.backfill.queued', recording_id=recording_id, batch_id=row['batch_id'])


def _linked_batch_ids(conn, row):
    found = []
    if row['batch_id']:
        found.append(row['batch_id'])
    extras = conn.execute(
        'SELECT batch_id FROM live_recording_batches WHERE recording_id=? ORDER BY linked_at, batch_id',
        (row['id'],)).fetchall()
    for item in extras:
        if item['batch_id'] not in found:
            found.append(item['batch_id'])
    return found


def _batch_saved_stamp(conn, batch_id):
    batch = conn.execute(
        'SELECT status, candidates, updated_at FROM batches WHERE id=?', (batch_id,)).fetchone()
    if batch is None or batch['status'] != 'ready':
        return None
    try:
        candidates = json.loads(batch['candidates'] or '[]')
    except json.JSONDecodeError:
        return None
    if not isinstance(candidates, list):
        return None
    if any(not isinstance(candidate, dict) or candidate.get('saved') is not True for candidate in candidates):
        return None
    return batch['updated_at']


def _merge_captures(ctx, recording_id, captures, batch_id):
    """Replace this batch's stamps and leave captures from the recording's other batches."""
    if not isinstance(captures, list) or len(captures) > 20:
        raise DomainError('invalid', '抓拍时间无效')
    batch = ctx.conn.execute('SELECT photos FROM batches WHERE id=?', (batch_id,)).fetchone()
    photos = set(json.loads(batch['photos'])) if batch else set()
    for photo_id in photos:
        ctx.conn.execute(
            'DELETE FROM live_captures WHERE recording_id=? AND photo_id=?',
            (recording_id, photo_id))
    seen = set()
    for item in captures:
        if not isinstance(item, dict):
            raise DomainError('invalid', '抓拍时间无效')
        photo = item.get('photo_id')
        offset = item.get('offset_seconds')
        index = item.get('item_index')
        label = item.get('label') or ''
        if not isinstance(photo, str) or photo not in photos or photo in seen:
            raise DomainError('invalid', '抓拍照片不属于这次批次')
        if isinstance(offset, bool) or not isinstance(offset, (int, float)) or not 0 <= float(offset) <= 24 * 60 * 60:
            raise DomainError('invalid', '抓拍时间无效')
        if type(index) is not int or not 1 <= index <= 999:
            raise DomainError('invalid', '抓拍序号无效')
        if not isinstance(label, str) or len(label) > 150:
            raise DomainError('invalid', '抓拍名称无效')
        seen.add(photo)
        ctx.conn.execute(
            '''INSERT INTO live_captures(recording_id,photo_id,offset_seconds,item_index,label)
               VALUES(?,?,?,?,?)''',
            (recording_id, photo, float(offset), index, label))


def _backfill_view(conn, recording_id):
    from inventory.models.errors import public_failure
    row = conn.execute('SELECT * FROM live_backfill_jobs WHERE id=?', (recording_id,)).fetchone()
    if row is None:
        return {'status': '', 'status_label': '', 'found': 0, 'batch_ids': [], 'error': ''}
    shown = public_failure(dict(row))
    try:
        payload = json.loads(row['result'] or '{}')
    except json.JSONDecodeError:
        payload = {}
    batch_ids = payload.get('batch_ids') if isinstance(payload, dict) else []
    if not isinstance(batch_ids, list):
        batch_ids = []
    error = shown.get('error') or ''
    labels = {'queued': '排队', 'retrying': '排队', 'running': '处理中', 'ready': '完成', 'failed': '失败'}
    return {
        'status': row['status'],
        'status_label': labels.get(row['status'], row['status']),
        'found': row['found_count'] or 0,
        'batch_ids': [item for item in batch_ids if isinstance(item, str)],
        'error': error if isinstance(error, str) else '',
    }


def _batch_fully_saved(conn, batch_id):
    batch = conn.execute('SELECT status, candidates FROM batches WHERE id=?', (batch_id,)).fetchone()
    if batch is None or batch['status'] != 'ready':
        return False
    try:
        candidates = json.loads(batch['candidates'] or '[]')
    except json.JSONDecodeError:
        return False
    if not isinstance(candidates, list):
        return False
    if not candidates:
        return True
    return all(isinstance(candidate, dict) and candidate.get('saved') is True for candidate in candidates)


def _batch_review_time(conn, batch_id):
    if not _batch_fully_saved(conn, batch_id):
        return None
    batch = conn.execute('SELECT updated_at FROM batches WHERE id=?', (batch_id,)).fetchone()
    parsed = _parse_time(batch['updated_at']) if batch else None
    if parsed is None:
        return None
    return parsed, batch['updated_at']


def _backfill_busy(conn, recording_id):
    job = conn.execute('SELECT status FROM live_backfill_jobs WHERE id=?', (recording_id,)).fetchone()
    return job is not None and job['status'] in ('queued', 'running', 'retrying')


def _retention_decision(conn, recording, live_stamp):
    """('set', stamp), ('clear', None), or ('keep', None).

    A recording still in progress keeps a deadline that was already written.
    Waiting for another segment does not erase it; after a day with no segment
    the recording is abandoned and that deadline can delete it. A backfill
    that is running again does not start a new clock. A failure keeps the
    first deadline already written. Success replaces it with the later review
    time. An empty ready batch counts as reviewed.
    """
    live_time = _parse_time(live_stamp)
    if live_time is None:
        return 'keep', None
    if recording['status'] in ('recording', 'awaiting_segments'):
        return 'keep', None
    if recording['status'] != 'ready' or not recording['video_relpath']:
        if recording['reviewed_at']:
            return 'keep', None
        return 'set', live_stamp
    job = conn.execute(
        'SELECT status, result, updated_at FROM live_backfill_jobs WHERE id=?',
        (recording['id'],)).fetchone()
    if job is None:
        return 'set', live_stamp
    if job['status'] in ('queued', 'running', 'retrying'):
        return 'keep', None
    if job['status'] == 'failed':
        if recording['reviewed_at']:
            return 'keep', None
        moments = [(live_time, live_stamp)]
        failed = _parse_time(job['updated_at'])
        if failed is not None:
            moments.append((failed, job['updated_at']))
        return 'set', max(moments)[1]
    if job['status'] != 'ready':
        return 'keep', None
    try:
        payload = json.loads(job['result'] or '{}')
    except json.JSONDecodeError:
        return 'keep', None
    batch_ids = payload.get('batch_ids') if isinstance(payload, dict) else None
    if not isinstance(batch_ids, list):
        return 'keep', None
    moments = [(live_time, live_stamp)]
    for batch_id in batch_ids:
        reviewed = _batch_review_time(conn, batch_id)
        if reviewed is None:
            return 'clear', None
        moments.append(reviewed)
    if not batch_ids:
        finished = _parse_time(job['updated_at'])
        if finished is not None:
            moments.append((finished, job['updated_at']))
    return 'set', max(moments)[1]


def _find(conn, recording_id):
    return conn.execute('SELECT * FROM live_recordings WHERE id=?', (recording_id,)).fetchone()


def _get(conn, recording_id):
    row = _find(conn, recording_id)
    if row is None:
        raise DomainError('not_found', RECORDING_MISSING)
    return row


def _segment_rows(conn, recording_id):
    return list(conn.execute(
        '''SELECT sequence, sha256, content_type, stored_name, byte_size
           FROM live_recording_segments WHERE recording_id=? ORDER BY sequence''',
        (recording_id,)))


def _digest(segments):
    return hashlib.sha256(''.join(segment['sha256'] for segment in segments).encode()).hexdigest()


def _lag(started, received):
    start = _parse_time(started)
    end = _parse_time(received)
    if start is None or end is None:
        return None
    return round((end - start).total_seconds(), 3)


def _client_time(value):
    parsed = _parse_time(value)
    if parsed is None:
        return ''
    return parsed.isoformat()


def _parse_time(value):
    if not isinstance(value, str) or not value or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _require_file_header(ctx, stored_name, family):
    path = _contained(ctx.data_dir, stored_name)
    header = path.read_bytes()[:12] if path.is_file() else b''
    if sniff_media(header) != family:
        raise DomainError('invalid', '片段不是完整的视频文件')


def _reject_new_header(ctx, stored_name):
    path = _contained(ctx.data_dir, stored_name)
    header = path.read_bytes()[:12] if path.is_file() else b''
    if sniff_media(header):
        raise DomainError('invalid', '片段开头是新的文件头，不能接到上一段后面')


def _require_hash(ctx, stored_name, digest, size):
    path = _contained(ctx.data_dir, stored_name)
    if not path.is_file():
        raise DomainError('invalid', '片段文件没有写入')
    data = path.read_bytes()
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise DomainError('invalid', '片段内容和校验不一致')


def _recording_dir(data_dir, recording_id):
    try:
        recording_id = identifier(recording_id)
    except DomainError:
        return None
    root = (Path(data_dir) / 'live-recordings').resolve()
    folder = (root / recording_id).resolve()
    if folder == root or root not in folder.parents:
        return None
    return folder


def _contained(data_dir, relative):
    if data_dir is None:
        raise DomainError('storage_unavailable', '录像目录不可用')
    root = (Path(data_dir) / 'live-recordings').resolve()
    path = (root / relative).resolve()
    if path != root and root not in path.parents:
        raise DomainError('invalid', '录像路径无效')
    return path
