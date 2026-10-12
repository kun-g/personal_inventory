"""Background job: after a live recording is ready, propose the items the stills missed."""
import json
import uuid
from pathlib import Path

from inventory.activity import event as activity_event
from inventory.batches.service import NoteKeptSeed, RetireUnsavedSeed, SeedCandidates
from inventory.context import Context
from inventory.errors import DomainError
from inventory.jobs import JobKind, JobResult, Retry
from inventory.live.intake import MAX_BATCH_PHOTOS, organize, plan_rows
from inventory.live.recordings import record_backfill_stage
from inventory.operations import apply
from photo_processing import ORIGIN_CONFLICT

NOTE = '录像补充：这次边拍边录漏掉或未能确认的物品，请核对。'


def install(app):
    def process(job):
        return _process(app, job)

    app.jobs.register(JobKind(
        'backfill', 'backfill', process,
        retry=Retry(max_attempts=3, delays=(5, 15)), priority=30, lease_seconds=900))


def _process(app, job):
    conn = app.db()
    try:
        result = _publish(app, conn, job)
    except Exception as exc:
        activity_event(app.config['DATA_DIR'], 'live.backfill.fail',
                       recording_id=job['id'], error=type(exc).__name__)
        if conn.in_transaction:
            conn.rollback()
        raise
    if conn.in_transaction:
        conn.commit()
    return result


def _publish(app, conn, job):
    recording_id = job['id']
    recording = conn.execute('SELECT * FROM live_recordings WHERE id=?', (recording_id,)).fetchone()
    if recording is None or recording['status'] == 'deleted' or not recording['video_relpath']:
        raise DomainError('invalid', '这段录像还不能整理')
    analyzer = app.config.get('BACKFILL_ANALYZE') or _organize
    analyzed = analyzer(app, job)
    if not isinstance(analyzed, dict):
        raise DomainError('invalid', '整理结果无效')
    # Captures are read from here on. A batch linked after this point requeues the job.
    record_stage(app, job, 'classify', 'end')
    locations = [dict(row) for row in conn.execute(
        'SELECT id, code, name FROM locations WHERE archived=0 ORDER BY name')]
    prepared = None
    for _attempt in range(5):
        captures, snapshot = _capture_snapshot(conn, recording_id)
        rows = plan_rows(analyzed.get('segments') or [], analyzed.get('candidates') or [],
                         captures, locations, video_name='边拍边录')
        prepared = [item for item in (_with_photos(app, conn, row) for row in rows) if item is not None]
        if _capture_snapshot(conn, recording_id)[1] == snapshot:
            break
    if conn.in_transaction:
        conn.commit()
    if prepared:
        app.jobs.notify('preview')
    prior_ids, fingerprints = _prior_seeds(job)
    batch_ids = []
    written = {}
    ctx = Context(conn, actor='worker', data_dir=app.config['DATA_DIR'],
                  photo_exists=app.photo_exists, require_user_photo=app.require_user_photo, jobs=app.jobs)
    activity_event(app.config['DATA_DIR'], 'live.backfill.write.start', recording_id=recording_id)
    try:
        for index, group in enumerate(_groups(prepared)):
            batch_id = str(uuid.uuid5(uuid.UUID(recording_id), f'live-backfill:{index}'))
            photos = []
            candidates = []
            for row in group:
                for photo in row['photos']:
                    if photo not in photos:
                        photos.append(photo)
                candidates.append({
                    'id': str(uuid.uuid5(uuid.UUID(batch_id), 'candidate:' + row['segment'])),
                    'name': row['name'], 'model': row['model'], 'category': row['category'],
                    'unit': row['unit'], 'notes': row['notes'], 'location_id': row['location_id'],
                    'quantity': row['quantity'], 'precision': row['precision'], 'photos': row['photos'],
                    'identity': 'pending', 'condition': 'untested',
                })
            outcome = apply(ctx, SeedCandidates({
                'id': batch_id, 'photos': photos, 'location_id': group[0]['location_id'],
                'note': NOTE, 'candidates': candidates, 'replace_unsaved': True,
                'seed_fingerprint': fingerprints.get(batch_id, ''),
            }))
            batch_ids.append(batch_id)
            # A kept draft must stay associated with the fingerprint of the last
            # backfill write. Hashing the draft would make the next run look untouched.
            if outcome.get('seed_kept'):
                written[batch_id] = fingerprints.get(batch_id) or 'kept'
            else:
                written[batch_id] = outcome['seed_fingerprint']
        for old in prior_ids:
            if old in batch_ids:
                continue
            retired = apply(ctx, RetireUnsavedSeed({
                'id': old, 'fingerprint': fingerprints.get(old, ''),
            }))
            if retired.get('retired'):
                continue
            if retired.get('reason') == 'saved':
                apply(ctx, NoteKeptSeed({'id': old, 'note': NOTE}))
            batch_ids.append(old)
            written[old] = fingerprints.get(old) or 'kept'
    except Exception as exc:
        activity_event(app.config['DATA_DIR'], 'live.backfill.write.fail',
                       recording_id=recording_id, error=type(exc).__name__)
        raise
    activity_event(app.config['DATA_DIR'], 'live.backfill.write.end',
                   recording_id=recording_id, count=len(batch_ids))
    return JobResult(values={
        'found_count': len(prepared), 'progress': 4,
        'result': json.dumps(
            {'batch_ids': batch_ids, 'fingerprints': written}, ensure_ascii=False),
    })


def _prior_seeds(job):
    try:
        payload = json.loads(job.get('result') or '{}')
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    ids = payload.get('prior_batch_ids')
    if not isinstance(ids, list):
        ids = payload.get('batch_ids')
    if not isinstance(ids, list):
        ids = []
    fingerprints = payload.get('fingerprints') if isinstance(payload.get('fingerprints'), dict) else {}
    return [item for item in ids if isinstance(item, str)], fingerprints


def record_stage(app, job, stage, phase):
    """Commit organize progress so a later batch link can see the capture point."""
    conn = app.db()
    record_backfill_stage(conn, job, stage, phase)
    if conn.in_transaction:
        conn.commit()


def _capture_snapshot(conn, recording_id):
    captures = [dict(row) for row in conn.execute(
        '''SELECT photo_id, offset_seconds, item_index, label FROM live_captures
           WHERE recording_id=? ORDER BY offset_seconds, item_index''',
        (recording_id,))]
    recording = conn.execute('SELECT batch_id FROM live_recordings WHERE id=?', (recording_id,)).fetchone()
    linked = [row['batch_id'] for row in conn.execute(
        'SELECT batch_id FROM live_recording_batches WHERE recording_id=? ORDER BY linked_at, batch_id',
        (recording_id,))]
    key = (
        recording['batch_id'] if recording else None,
        tuple(linked),
        tuple((item['photo_id'], item['offset_seconds'], item['item_index'], item['label']) for item in captures),
    )
    return captures, key


def _with_photos(app, conn, row):
    from photo_processing import save_original
    blobs = [blob for blob in row.get('frame_bytes') or [] if isinstance(blob, (bytes, bytearray))]
    if not blobs:
        for path in row.get('frame_files') or []:
            file = Path(path)
            if file.is_file():
                blobs.append(file.read_bytes())
            if len(blobs) == 3:
                break
    blobs = blobs[:3]
    if not blobs:
        raise DomainError('invalid', '整理结果缺少截图')
    folder = Path(app.config['DATA_DIR']) / 'photos'
    photos = []
    for blob in blobs:
        try:
            photo_id = save_original(folder, conn, blob)
        except DomainError as exc:
            if exc.message != ORIGIN_CONFLICT:
                raise
            continue
        if photo_id not in photos:
            photos.append(photo_id)
    if not photos:
        return None
    return {**row, 'photos': photos}


def _groups(rows):
    groups, current, count = [], [], 0
    for row in rows:
        needed = len(row['photos'])
        if current and count + needed > MAX_BATCH_PHOTOS:
            groups.append(current)
            current, count = [], 0
        current.append(row)
        count += needed
    if current:
        groups.append(current)
    return groups


def _organize(app, job):
    from inventory.models.anthropic import AnthropicVisionModel
    recording = app.db().execute('SELECT * FROM live_recordings WHERE id=?', (job['id'],)).fetchone()
    root = (Path(app.config['DATA_DIR']) / 'live-recordings').resolve()
    video = (root / recording['video_relpath']).resolve()
    if root not in video.parents or not video.is_file():
        raise DomainError('invalid', '找不到这段录像')
    out = root / recording['id'] / 'intake'
    model = AnthropicVisionModel(timeout=180)

    def complete(content, system, max_tokens):
        return model.complete_content(content, system=system or '', max_tokens=max_tokens)

    existing = [dict(row) for row in app.db().execute(
        "SELECT name, model, category FROM items WHERE condition!='disposed'")]
    taxonomy = Path(__file__).resolve().parent / 'taxonomy.json'

    def on_stage(stage, phase, **extra):
        activity_event(app.config['DATA_DIR'], f'live.backfill.{stage}.{phase}',
                       recording_id=job['id'], **extra)
        record_stage(app, job, stage, phase)

    return organize(video, out, complete=complete, existing=existing,
                    taxonomy=taxonomy if taxonomy.is_file() else None, on_stage=on_stage)
