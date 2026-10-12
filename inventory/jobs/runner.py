"""One claim/finish loop, independent lanes, no framework or schema side effects.

Table/column names are fixed here; registered handlers only supply business work.
Single-attempt legacy tables have no counter: attempts is inferred as 0/1 (not
an execution audit across crashes). Durable counters remain untouched elsewhere.
"""
from dataclasses import dataclass, field
import json
import sqlite3
import threading
import time

from inventory.db import immediate
from inventory.errors import DomainError
from inventory.models.errors import encode_failure, public_failure
from inventory.values import now

# kind: (table, primary key, writable fields). This is the dynamic SQL allowlist.
TABLES = {
    'preview': ('photo_jobs', 'id', {'status', 'attempts', 'error'}),
    'recognition': ('recognition_jobs', 'id', {'status', 'candidate', 'error', 'updated_at'}),
    'batch': ('batches', 'id', {'status', 'attempts', 'retry_at', 'error', 'version', 'updated_at', 'progress', 'candidates'}),
    'feedback': ('batch_feedback', 'id', {'status', 'result', 'error', 'updated_at'}),
    'showcase': ('showcase_jobs', 'photo_id', {'status', 'attempts', 'started_at', 'error', 'result'}),
    'backfill': ('live_backfill_jobs', 'id', {
        'status', 'attempts', 'retry_at', 'error', 'progress', 'found_count', 'result', 'started_at', 'updated_at'}),
}


def job_ref(kind, row):
    return {'kind': kind, 'id': row[TABLES[kind][1]], 'status': stored_status(row)}


def stored_status(row):
    status = {'fallback': 'ready', 'superseded': 'cancelled'}.get(row['status'], row['status'])
    try:
        metadata = json.loads(dict(row).get('error') or '{}')
    except ValueError:
        metadata = {}
    if isinstance(metadata, dict) and metadata.get('job_status') == 'cancelled':
        status = 'cancelled'
    return status


def cancelled_error(raw):
    value = public_failure({'error': raw})
    return json.dumps({'error': value.get('error'), 'code': value.get('error_code'),
                       'retry': value.get('retry'), 'details': value.get('details', {}),
                       'job_status': 'cancelled'}, ensure_ascii=False)


@dataclass(frozen=True)
class Retry:
    max_attempts: int = 1
    delays: tuple = ()

    def delay(self, exc, attempts):
        if (attempts >= self.max_attempts or isinstance(exc, FileNotFoundError)
                or not getattr(exc, 'retryable', True)
                or isinstance(exc, DomainError) and exc.retry == 'never'):
            return None
        return self.delays[attempts - 1]


@dataclass
class JobResult:
    status: str = 'ready'
    values: dict = field(default_factory=dict)
    # Called in the guarded completion transaction, before marking the job done.
    publish: object = None
    close: object = None


@dataclass
class JobKind:
    name: str
    lane: str
    handle: object
    photos: object = None
    require_preview: bool = False
    retry: Retry = field(default_factory=Retry)
    priority: int = 10
    prepare: object = None
    recover: object = None
    lease_seconds: float | None = None


class Runner:
    def __init__(self, *, connection, scope, folder, log_error, clock=None):
        self.connection, self.scope, self.folder = connection, scope, folder
        self.log_error = log_error
        self.clock = clock or (lambda: time.time())
        self.kinds = {}
        self.events = {lane: threading.Event() for lane in ('preview', 'model', 'showcase', 'backfill')}
        self._claim_sequence = 0
        self._last_claim = {}
        self._claim_lock = threading.Lock()
        self.started = False

    def register(self, kind):
        if kind.name not in TABLES or kind.name in self.kinds or kind.lane not in self.events:
            raise ValueError('invalid or duplicate job registration')
        self.kinds[kind.name] = kind

    def notify(self, kind):
        # Old operations recorded this domain name, before task kinds were public.
        kind = 'batch' if kind == 'batches' else kind
        self.events[self.kinds[kind].lane].set()

    def previews_ready(self, conn, kind, job):
        if kind.photos is None:
            return True
        for photo in kind.photos(job):
            row = conn.execute('SELECT status FROM photo_jobs WHERE id=?', (photo,)).fetchone()
            if row and row['status'] in ('queued', 'running'):
                return False
            # Recognition reports a failed/missing preview; showcase waits for repair.
            if kind.require_preview and ((row and row['status'] != 'ready') or not (self.folder / photo).is_file()):
                return False
        return True

    def _get(self, conn, kind, identifier):
        table, key, _ = TABLES[kind.name]
        # inventory-sql: allow-dynamic photo_jobs,recognition_jobs,batches,batch_feedback,showcase_jobs,live_backfill_jobs -- fixed TABLES identifiers
        row = conn.execute(f'SELECT * FROM {table} WHERE {key}=?', (identifier,)).fetchone()
        return dict(row) if row else None

    def _update(self, conn, kind, identifier, values):
        table, key, allowed = TABLES[kind.name]
        if not values.keys() <= allowed:
            raise ValueError('job update outside registered columns')
        columns = ','.join(f'{column}=?' for column in values)
        # inventory-sql: allow-dynamic photo_jobs,recognition_jobs,batches,batch_feedback,showcase_jobs,live_backfill_jobs -- TABLES and validated column whitelist
        conn.execute(f'UPDATE {table} SET {columns} WHERE {key}=?', (*values.values(), identifier))

    def _pending(self, conn, kind):
        table, _, fields = TABLES[kind.name]
        condition = "status='queued'"
        params = ()
        if 'retry_at' in fields:
            condition += " OR (status='retrying' AND retry_at<=?)"
            params = (self.clock(),)
        order = 'created_at,rowid' if kind.name in ('batch', 'feedback', 'backfill') else 'rowid'
        # inventory-sql: allow-dynamic photo_jobs,recognition_jobs,batches,batch_feedback,showcase_jobs,live_backfill_jobs -- fixed TABLES identifiers and internal query fragments
        rows = conn.execute(f'SELECT * FROM {table} WHERE {condition} ORDER BY {order}', params).fetchall()
        return next((dict(row) for row in rows if self.previews_ready(conn, kind, row)), None)

    def _recover(self, conn, kind, *, startup=False):
        table, key, fields = TABLES[kind.name]
        if not startup and kind.lease_seconds is None:
            return
        condition, params = "status='running'", ()
        if not startup:
            condition += ' AND (started_at IS NULL OR started_at<=?)'
            params = (self.clock() - kind.lease_seconds,)
        # inventory-sql: allow-dynamic photo_jobs,recognition_jobs,batches,batch_feedback,showcase_jobs,live_backfill_jobs -- fixed TABLES identifiers and internal lease predicate
        rows = conn.execute(f'SELECT * FROM {table} WHERE {condition}', params).fetchall()
        if rows:
            with immediate(conn):
                # Recheck after taking the write lock; a concurrent completion wins.
                # inventory-sql: allow-dynamic photo_jobs,recognition_jobs,batches,batch_feedback,showcase_jobs,live_backfill_jobs -- fixed TABLES identifiers and internal lease predicate
                for row in conn.execute(f'SELECT * FROM {table} WHERE {condition}', params).fetchall():
                    values = {'status': 'queued'}
                    if 'started_at' in fields:
                        values['started_at'] = None
                    self._update(conn, kind, row[key], values)

    def start(self, *, enabled, threads=True):
        if not enabled or self.started:
            return
        with self.scope():
            conn = self.connection()
            for kind in self.kinds.values():
                self._recover(conn, kind, startup=True)
                if kind.recover:
                    kind.recover()
        self.started = True
        if threads:
            for lane in self.events:
                threading.Thread(target=lambda lane=lane: self._worker(lane), daemon=True,
                                 name='inventory-' + lane).start()

    def _worker(self, lane):
        wake = self.events[lane]
        while True:
            wake.clear()  # A notification during the scan/work remains set.
            try:
                if self.run_one(lane=lane):
                    continue
            except Exception as exc:
                self.log_error(f'{lane} worker failed; retrying', exc)
            wake.wait(2)

    def run_one(self, kind=None, *, lane=None):
        names = (kind,) if isinstance(kind, str) else kind
        with self._claim_lock:
            kinds = sorted((k for k in self.kinds.values()
                            if (names is None or k.name in names) and (lane is None or k.lane == lane)),
                           key=lambda k: (k.priority, self._last_claim.get(k.name, 0)))
        with self.scope():
            conn = self.connection()
            for spec in kinds:
                if spec.prepare:
                    spec.prepare(conn)
                self._recover(conn, spec)
                if self._pending(conn, spec) is None:
                    continue  # Idle ticks never take a write lock.
                with immediate(conn):
                    job = self._pending(conn, spec)
                    if job is None:
                        continue
                    _, key, fields = TABLES[spec.name]
                    changes = {'status': 'running'}
                    if 'attempts' in fields:
                        changes['attempts'] = job['attempts'] + 1
                    if 'retry_at' in fields:
                        changes['retry_at'] = None
                    if 'started_at' in fields:
                        changes['started_at'] = self.clock()
                    if 'updated_at' in fields:
                        changes['updated_at'] = now()
                    if spec.name == 'batch':
                        changes['version'] = job['version'] + 1
                    self._update(conn, spec, job[key], changes)
                    job.update(changes)
                # Equal-priority kinds take turns; an idle/dependency-blocked kind
                # keeps its place. Feedback retains its explicit higher priority.
                with self._claim_lock:
                    self._claim_sequence += 1
                    self._last_claim[spec.name] = self._claim_sequence
                self._execute(conn, spec, job)
                return True
        return False

    def _execute(self, conn, spec, job):
        result = None
        try:
            try:
                result = spec.handle(job)
                self._finish(conn, spec, job, result)
            except Exception as exc:
                # A failed publication transaction has already rolled back. Feedback
                # has no lease: record its failure in a new transaction so the user
                # can retry without restarting, preserving the original candidates.
                if isinstance(exc, sqlite3.Error) and spec.name != 'feedback':
                    raise
                self.log_error(f'{spec.name} job {job[TABLES[spec.name][1]]} failed', exc)
                if isinstance(exc, sqlite3.Error):
                    exc = DomainError('storage_unavailable', '重新整理结果保存失败，请稍后重试。',
                                      details={'reason': 'storage'})
                delay = spec.retry.delay(exc, job.get('attempts', 1))
                failure = JobResult(
                    values={'error': encode_failure(exc, feedback=spec.name == 'feedback')})
                failure.status = 'retrying' if delay is not None else 'failed'
                if 'retry_at' in TABLES[spec.name][2]:
                    failure.values['retry_at'] = self.clock() + delay if delay is not None else None
                self._finish(conn, spec, job, failure)
        finally:
            if result and result.close:
                result.close()
        if spec.name == 'preview':
            # Both recognition and showcase can now become eligible.
            for event in self.events.values():
                event.set()

    def _finish(self, conn, spec, job, result):
        _, key, fields = TABLES[spec.name]
        with immediate(conn):
            current = self._get(conn, spec, job[key])
            if (not current or current['status'] != 'running'
                    or 'attempts' in fields and current['attempts'] != job['attempts']):
                return  # Cancellation / newer lease owns the row and output files.
            values = {'status': result.status, 'error': None, **result.values}
            if result.publish:
                values.update(result.publish(conn, current) or {})
            if 'started_at' in fields:
                values['started_at'] = None
            if 'updated_at' in fields:
                values['updated_at'] = now()
            if spec.name == 'batch':
                values['version'] = current['version'] + 1
            self._update(conn, spec, job[key], values)

    def get(self, kind, identifier):
        if kind not in self.kinds:
            raise DomainError('not_found', '任务类型不存在')
        spec = self.kinds[kind]
        with self.scope():
            conn = self.connection()
            row = self._get(conn, spec, identifier)
            if row is None:
                raise DomainError('not_found', '任务不存在')
            value = public_failure(row)
            status = stored_status(row)
            if status == 'queued' and not self.previews_ready(conn, spec, row):
                status = 'waiting'
            if kind == 'batch':
                total = len(json.loads(row['photos']))
                completed = row.get('progress', 0)
            elif kind == 'backfill':
                total = 4
                completed = total if status == 'ready' else int(row.get('progress') or 0)
            else:
                total = 1
                completed = row.get('progress', int(status == 'ready'))
            refs = {'preview': '/photos/{id}', 'recognition': '/api/items/{item_id}/recognition',
                    'batch': '/api/batches/{id}', 'feedback': '/api/batches/{batch_id}',
                    'showcase': '/photos/{photo_id}', 'backfill': '/api/live/recordings/{id}'}
            result_ref = refs[kind].format(**row)
            if kind == 'showcase' and row['status'] == 'ready':
                result_ref = '/photos/' + row['photo_id'][:64] + '.showcase.jpg'
            inferred_attempts = int(row['status'] != 'queued')
            if kind == 'feedback' and row['status'] == 'superseded':
                inferred_attempts = int(row['error'] is not None or row['result'] is not None)
            return {'kind': kind, 'id': identifier, 'status': status,
                    'attempts': row.get('attempts', inferred_attempts),
                    'progress': {'completed': completed, 'total': total},
                    'error_code': value.get('error_code'), 'error': value.get('error'),
                    'retry': value.get('retry'), 'details': value.get('details', {}),
                    'retry_at': row.get('retry_at'), 'result_ref': result_ref}
