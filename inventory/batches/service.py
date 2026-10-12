"""Shared candidate validation and atomic batch commit for web and agent commands."""
import hashlib
import json
import uuid

from inventory import _operations_impl as operations
from inventory.commands import Command
from inventory.errors import DomainError, NOT_FOUND_MESSAGE
from inventory.models.errors import public_failure
from inventory.jobs import job_ref
from inventory.items.service import (
    ITEM_FIELDS, adopt_candidate_attributes, create_candidate, parse_attribute_selection,
    seal_attribute_selection, validate_candidate)
from inventory.values import now, photo_id as validate_photo_id
from inventory.quantities import quantity_locked

NOTE_LIMIT = 1000
NOTES_TOTAL_LIMIT = 3000
BATCH_PHOTO_LIMIT = 20

def public(conn, row):
    value=public_failure(row)
    value['job'] = job_ref('batch', row)
    for k in ['photos','candidates','photo_notes','dismissed_links']:value[k]=json.loads(value[k])
    # Derive links from authoritative inventory instead of rewriting old batches.
    links={}
    own_items={r['id'] for r in value['candidates'] if r['saved']}
    for item in conn.execute('SELECT id,name,photos FROM items'):
        if item['id'] in own_items or item['id']==value.get('source_item_id'):continue
        for photo in json.loads(item['photos']):
            if photo in value['photos']:links.setdefault(photo,[]).append({'id':item['id'],'name':item['name']})
    value['existing_links']=links
    value['feedback']=[public_failure(j) for j in conn.execute('SELECT id,candidate_ids,opinion,status,result,error,created_at FROM batch_feedback WHERE batch_id=? ORDER BY created_at',(value['id'],))]
    for j in value['feedback']:
        j['job'] = job_ref('feedback', j)
        j['candidate_ids']=json.loads(j['candidate_ids'])
        j['result']=json.loads(j['result']) if j['result'] else None
    return value

def get(conn, bid):
    row=conn.execute('SELECT * FROM batches WHERE id=?',(bid,)).fetchone()
    if not row:raise DomainError('not_found', NOT_FOUND_MESSAGE)
    return row

def notes_conflict(prior, error='这些照片已提交且说明不同；新说明尚未保存，请打开原批次核对'):
    raise DomainError('batch_notes_conflict', error, details={'batch_id': prior['id']})


def _collect(ctx, b):
    conn = ctx.conn
    try:bid=str(uuid.UUID(b.get('id','')))
    except (ValueError,TypeError,AttributeError):raise DomainError('invalid','批次编号无效')
    photos=b.get('photos');loc=b.get('location_id');source=b.get('source_item_id')
    if not isinstance(photos,list) or not 1<=len(photos)<=BATCH_PHOTO_LIMIT or any(not isinstance(p,str) for p in photos) or len(set(photos))!=len(photos):raise DomainError('invalid',f'每批选择 1–{BATCH_PHOTO_LIMIT} 张不同照片')
    note=b.get('note','');photo_notes=b.get('photo_notes',{})
    if not isinstance(note,str) or len(note)>NOTE_LIMIT:raise DomainError('invalid','整批说明需为文本，最多 1000 字')
    if not isinstance(photo_notes,dict) or any(p not in photos or not isinstance(v,str) or len(v)>NOTE_LIMIT for p,v in photo_notes.items()):raise DomainError('invalid','单张说明需对应本批次照片，每段最多 1000 字')
    if len(note)+sum(map(len,photo_notes.values()))>NOTES_TOTAL_LIMIT:raise DomainError('invalid','整批与单张说明合计最多 3000 字')
    if not conn.execute('SELECT 1 FROM locations WHERE id=?',(loc,)).fetchone():raise DomainError('invalid','请先选择存放位置')
    for p in photos:
        validate_photo_id(p, message='照片尚未保存')
        if not ctx.photo_exists(p):raise DomainError('invalid','照片尚未保存')
    for photo_id in photos:ctx.require_user_photo(photo_id)
    if source is not None:
        parent=conn.execute('SELECT * FROM items WHERE id=?',(source,)).fetchone() if isinstance(source,str) else None
        if not parent or not set(photos).issubset(json.loads(parent['photos'])):raise DomainError('invalid','来源物品或照片无效')
    old=conn.execute('SELECT * FROM batches WHERE id=?',(bid,)).fetchone()
    if old:
        if json.loads(old['photos'])!=photos or old['location_id']!=loc or old['source_item_id']!=source:notes_conflict(old,'该批次已提交且照片、位置或来源不同；本次修改尚未保存，请打开原批次核对')
        if old['note']!=note or json.loads(old['photo_notes'])!=photo_notes:notes_conflict(old)
        return public(conn, old), False
    conflict=None
    for prior in conn.execute('SELECT * FROM batches ORDER BY created_at'):
        if set(photos)==set(json.loads(prior['photos'])) and prior['source_item_id']==source:
            if prior['note']==note and json.loads(prior['photo_notes'])==photo_notes:return public(conn, prior), False
            if conflict is None:conflict=prior
    if conflict is not None:notes_conflict(conflict)
    conn.execute('INSERT INTO batches(id,photos,location_id,status,created_at,updated_at,source_item_id,note,photo_notes) VALUES(?,?,?,?,?,?,?,?,?)',(bid,json.dumps(photos),loc,'queued',now(),now(),source,note,json.dumps(photo_notes,ensure_ascii=False)))
    ctx._notify('batches')
    return public(conn, get(conn, bid)), True

def committed_photo_assessments(conn, item_id):
    """Read trusted observations retained on the candidate that created an item."""
    from inventory.items.service import bound_assessments
    result = []
    for batch in conn.execute("""SELECT b.candidates FROM batches b WHERE EXISTS
        (SELECT 1 FROM json_each(b.candidates) c WHERE json_extract(c.value,'$.id')=?)""", (item_id,)):
        for candidate in json.loads(batch['candidates']):
            if candidate.get('id') == item_id and candidate.get('saved'):
                result.extend(bound_assessments(candidate.get('photo_assessments'), candidate['photos']))
    return result


def validate_candidates(ctx, b, rows):
    if not isinstance(rows,list) or len(rows)>240:raise DomainError('invalid','最多 240 个候选')
    saved={r['id']:r for r in b['candidates'] if r['saved']}
    original={r['id']:r for r in b['candidates']}
    checked=[];seen=set();fields_by_id={}
    for r in rows:
        if not isinstance(r,dict):raise DomainError('invalid', 'The browser (or proxy) sent a request that this server could not understand.')
        try:rid=str(uuid.UUID(r.get('id','')))
        except (ValueError,TypeError,AttributeError):raise DomainError('invalid','候选编号无效')
        if rid in seen:raise DomainError('invalid','候选编号重复')
        seen.add(rid)
        if rid in saved:
            checked.append(saved[rid]);continue
        fields=validate_candidate(ctx, {**r,'id':rid}, b['photos'])
        fields_by_id[rid]=fields
        photos=json.loads(fields['photos'])
        trusted={k:original[rid][k] for k in ('quantity_locked','quantity_evidence','source_candidate_ids') if rid in original and k in original[rid]}
        if rid not in original:
            # Unsaved replacements retain photo-bound locks. Saved rows are immutable
            # inventory history, not contributors to a newly discovered item in that photo.
            sources=[source for source in b['candidates']
                     if not source['saved'] and set(source['photos']) & set(photos) and quantity_locked(source,b)]
            if sources:
                trusted['quantity_locked']=True
                trusted['source_candidate_ids']=list(dict.fromkeys(
                    ancestor for source in sources for ancestor in source.get('source_candidate_ids',[source['id']])))
                evidence=list(dict.fromkeys(value for source in sources for value in source.get('quantity_evidence',[])))
                if evidence:trusted['quantity_evidence']=evidence
        from inventory.items.service import bound_assessments
        trusted['photo_assessments']=bound_assessments(original.get(rid, {}).get('photo_assessments'), photos)
        trusted['quantity_locked']=quantity_locked({'photos':photos,**trusted},b)
        # Keep the server extraction. A client document is not trusted; adoption is a separate selection.
        if isinstance(original.get(rid, {}).get('attributes'), dict):
            trusted['attributes']=original[rid]['attributes']
        selection = seal_attribute_selection(ctx.actor, parse_attribute_selection(r.get('attribute_selection')))
        if selection is not None:
            trusted['attribute_selection'] = selection
        checked.append({**fields,**trusted,'feedback_history':original.get(rid,{}).get('feedback_history',[]),'id':rid,'photos':photos,'selected':r.get('selected') is True,'saved':False})
    if not set(saved).issubset(seen):raise DomainError('invalid','已入库条目不能从批次删除')
    return checked, fields_by_id

def _separate_ids(payload, rows):
    ids = payload.get('separate_candidate_ids', [])
    selected = {row['id'] for row in rows if row['selected'] and not row['saved']}
    if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids) or set(ids) - selected:
        raise DomainError('invalid', '只有本次选中候选可声明为另一件实物')
    return ids


def _commit(ctx, batch, rows, reason, separate_ids=()):
    for row in rows:
        if not row['selected'] or row['saved']:
            continue
        if row['id'] not in separate_ids and all(photo in batch['existing_links'] for photo in row['photos']):
            raise DomainError('already_linked', '照片已关联库存，请打开已有物品，避免重复入库')
        create_candidate(ctx, row, batch['photos'], reason=reason)
        adopt_candidate_attributes(ctx, row, reason=reason)
        row.update(saved=True, selected=False)


class CollectBatch(Command):
    fields = frozenset(('id', 'photos', 'location_id', 'source_item_id', 'note', 'photo_notes', 'reason'))
    kind = 'batch.collect'
    required_operation = False
    reason_required = False

    def _execute(self, ctx):
        if self.reason_required:
            operations._reason(ctx, self.payload.get('reason'))
        result, created = _collect(ctx, self.payload)
        return operations.Result(result, status=201 if created else 200)


class AgentCollectBatch(CollectBatch):
    uuid_target = True
    kind = 'agent_collect'
    required_operation = True
    reason_required = True


class SaveDraft(Command):
    fields = frozenset(('version', 'candidates'))
    kind = 'batch.save'
    required_operation = False
    commit = False

    def _canonical_payload(self):
        payload = super()._canonical_payload()
        rows = payload.get('candidates')
        if isinstance(rows, list):
            accepted = ITEM_FIELDS | {'id', 'selected', 'attribute_selection'}
            payload['candidates'] = [{key: value for key, value in row.items() if key in accepted}
                                     if isinstance(row, dict) else row for row in rows]
        return payload

    def _execute(self, ctx):
        conn, payload, bid = ctx.conn, self.payload, self.target
        batch = public(conn, get(conn, bid))
        if batch['status'] != 'ready':
            raise DomainError('busy' if batch['status'] in ('queued', 'running') else 'invalid_state', '请等待识别完成，或转为手动整理')
        operations._expect_version(batch['version'], payload.get('version'), '批次已更新，请重新打开；当前编辑内容仍保留在本机')
        if any(job['status'] in ('queued','running') for job in batch['feedback']):
            raise DomainError('busy', '这一组正在重新整理，请等待结果后再保存')
        rows, _ = validate_candidates(ctx, batch, payload.get('candidates'))
        if self.commit:
            if not any(row['selected'] and not row['saved'] for row in rows):
                raise DomainError('invalid', '请先勾选要入库的候选')
            saving = sum(1 for row in rows if row['selected'] and not row['saved'])
            _commit(ctx, batch, rows, operations._reason(ctx, None, default='批量整理后确认入库'),
                    _separate_ids(payload, rows))
            ctx.record_event('batch.commit', batch_id=bid, saved=saving)
        conn.execute('UPDATE batches SET candidates=?,version=version+1,updated_at=? WHERE id=?',
                     (json.dumps(rows), now(), bid))
        return public(conn, get(conn, bid))


class CommitBatch(SaveDraft):
    fields = SaveDraft.fields | {'separate_candidate_ids'}
    kind = 'batch_commit'
    required_operation = True
    conflict = '操作已经提交，请重新打开批次'
    commit = True


class CommitCandidates(Command):
    fields = frozenset(('version', 'candidate_ids', 'changes', 'reason', 'separate_candidate_ids'))
    kind = 'agent_commit'

    def _execute(self, ctx):
        conn, payload, bid = ctx.conn, self.payload, self.target
        reason = operations._reason(ctx, payload.get('reason'))
        ids, changes = payload.get('candidate_ids'), payload.get('changes', {})
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            raise DomainError('invalid', '请选择不重复的候选编号')
        if not isinstance(changes, dict) or set(changes) - set(ids):
            raise DomainError('invalid', '只能修改本次选择的候选')
        batch = public(conn, get(conn, bid))
        if batch['status'] != 'ready':
            raise DomainError('busy' if batch['status'] in ('queued', 'running') else 'invalid_state', '请等待整理完成并重新读取批次版本')
        operations._expect_version(batch['version'], payload.get('version'), '请等待整理完成并重新读取批次版本')
        if any(job['status'] in ('queued', 'running') for job in batch['feedback']):
            raise DomainError('busy', '这组物品正在重新整理，请稍后')
        rows = batch['candidates']
        if set(ids) - {row['id'] for row in rows if not row['saved']}:
            raise DomainError('invalid', '候选不存在或已经入库')
        for row in rows:
            if row['id'] not in ids:
                continue
            patch = changes.get(row['id'], {})
            if not isinstance(patch, dict) or set(patch) - ITEM_FIELDS:
                raise DomainError('invalid', '候选字段无效')
            fields = validate_candidate(ctx, {**row, **patch}, batch['photos'])
            row.update(fields, photos=json.loads(fields['photos']), selected=True)
        saving = sum(1 for row in rows if row['id'] in ids and not row['saved'])
        _commit(ctx, batch, [row for row in rows if row['id'] in ids], reason, _separate_ids(payload, rows))
        ctx.record_event('batch.commit', batch_id=bid, saved=saving)
        conn.execute('UPDATE batches SET candidates=?,version=version+1,updated_at=? WHERE id=?',
                     (json.dumps(rows), now(), bid))
        return public(conn, get(conn, bid))


class RetryBatch(Command):
    kind = 'batch.retry'
    required_operation = False
    replay_status = 202

    def _execute(self, ctx):
        conn, bid = ctx.conn, self.target
        batch = public(conn, get(conn, bid))
        if batch['status'] == 'ready':
            raise DomainError('invalid_state', '这批照片已有整理结果')
        if batch['status'] == 'failed':
            conn.execute("UPDATE batches SET status='queued',attempts=0,retry_at=NULL,error=NULL,version=version+1,updated_at=? WHERE id=?", (now(), bid))
        ctx._notify('batches')
        return operations.Result(public(conn, get(conn, bid)), status=202)


class ManualBatch(Command):
    kind = 'batch.manual'
    required_operation = False

    def _execute(self, ctx):
        from inventory.batches.candidates import normalize_quantity, recognized_candidate
        conn, bid = ctx.conn, self.target
        batch = public(conn, get(conn, bid))
        if batch['status'] == 'ready':
            return batch
        rows = batch['candidates']
        for photo in batch['photos'][batch['progress']:]:
            row = dict(name='待确认物品', notes='手动整理：请核对照片，可拆分或合并候选。')
            row.update(normalize_quantity(row, batch, [photo], [], set()))
            rows.append(recognized_candidate(row, batch, [photo], batch['location_id']))
        # Keep the legacy workspace 'ready' state while recording that AI was cancelled.
        from inventory.jobs.runner import cancelled_error
        conn.execute("UPDATE batches SET status='ready',candidates=?,progress=?,error=?,retry_at=NULL,version=version+1,updated_at=? WHERE id=?",
                     (json.dumps(rows), len(batch['photos']), cancelled_error(get(conn, bid)['error']), now(), bid))
        return public(conn, get(conn, bid))


KEPT_SEED_NOTE = '已入库的物品仍留在这一批，请勿把未入库的建议重复入库。'


def _json_field(batch, key, fallback):
    value = batch[key]
    if isinstance(value, str):
        try:
            value = json.loads(value or '')
        except json.JSONDecodeError:
            return None
    return fallback if value is None else value


def _candidate_rows(batch):
    rows = _json_field(batch, 'candidates', [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return None
    return rows


def seed_fingerprint(batch):
    """Identity of the supplement batch last written by backfill, not of a later draft."""
    rows = _candidate_rows(batch)
    photo_notes = _json_field(batch, 'photo_notes', {})
    dismissed = _json_field(batch, 'dismissed_links', [])
    if rows is None or not isinstance(photo_notes, dict) or not isinstance(dismissed, list):
        return ''
    body = {
        'note': batch['note'] or '',
        'candidates': rows,
        'photo_notes': photo_notes,
        'dismissed_links': dismissed,
    }
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def _feedback_busy(conn, batch_id):
    return conn.execute(
        "SELECT 1 FROM batch_feedback WHERE batch_id=? AND status IN ('queued', 'running')",
        (batch_id,)).fetchone() is not None


def _any_saved(batch):
    rows = _candidate_rows(batch)
    return rows is None or any(row.get('saved') is True for row in rows)


def _stored_fingerprint(conn, batch_id):
    row = conn.execute(
        'SELECT fingerprint FROM batch_seed_fingerprints WHERE batch_id=?', (batch_id,)).fetchone()
    return row['fingerprint'] if row else ''


def _remember_fingerprint(conn, batch_id):
    row = conn.execute('SELECT * FROM batches WHERE id=?', (batch_id,)).fetchone()
    fingerprint = seed_fingerprint(row)
    conn.execute(
        '''INSERT INTO batch_seed_fingerprints(batch_id, fingerprint) VALUES(?,?)
           ON CONFLICT(batch_id) DO UPDATE SET fingerprint=excluded.fingerprint''',
        (batch_id, fingerprint))
    return fingerprint


def _untouched_seed(conn, existing, payload):
    """Replace a supplement only when it is still the batch backfill itself wrote."""
    if payload.get('replace_unsaved') is not True:
        return False
    if existing['status'] != 'ready' or _feedback_busy(conn, existing['id']) or _any_saved(existing):
        return False
    stored = _stored_fingerprint(conn, existing['id'])
    return bool(stored) and stored == seed_fingerprint(existing)


def _seed_keep_reason(conn, existing):
    if existing['status'] != 'ready' or _feedback_busy(conn, existing['id']):
        return 'busy'
    if _any_saved(existing):
        return 'saved'
    return 'draft'


def _batch_id(value, message='批次编号无效'):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise DomainError('invalid', message) from None


def write_seed(ctx, payload):
    """Insert or replace one supplement and store its fingerprint in this transaction."""
    conn = ctx.conn
    bid = _batch_id(payload.get('id', ''))
    photos, loc = payload.get('photos'), payload.get('location_id')
    note = payload.get('note') or ''
    incoming = payload.get('candidates')
    if not isinstance(photos, list) or not 1 <= len(photos) <= BATCH_PHOTO_LIMIT or len(set(photos)) != len(photos):
        raise DomainError('invalid', f'每批选择 1–{BATCH_PHOTO_LIMIT} 张不同照片')
    if not isinstance(note, str) or len(note) > NOTE_LIMIT:
        raise DomainError('invalid', '整批说明需为文本，最多 1000 字')
    if not isinstance(incoming, list) or not incoming:
        raise DomainError('invalid', '请提供要核对的候选')
    if not conn.execute('SELECT 1 FROM locations WHERE id=?', (loc,)).fetchone():
        raise DomainError('invalid', '请先选择存放位置')
    for photo in photos:
        validate_photo_id(photo, message='照片尚未保存')
        if not ctx.photo_exists(photo):
            raise DomainError('invalid', '照片尚未保存')
        ctx.require_user_photo(photo)
    existing = conn.execute('SELECT * FROM batches WHERE id=?', (bid,)).fetchone()
    replacing = existing is not None and _untouched_seed(conn, existing, payload)
    if existing is not None and not replacing:
        result = public(conn, existing)
        if payload.get('replace_unsaved') is True:
            reason = _seed_keep_reason(conn, existing)
            result['seed_kept'] = reason
            ctx.record_event('live.backfill.seed_kept', batch_id=bid, reason=reason)
        result['seed_fingerprint'] = _stored_fingerprint(conn, bid)
        return result
    rows = []
    seen = set()
    for raw in incoming:
        if not isinstance(raw, dict):
            raise DomainError('invalid', '候选无效')
        cid = _batch_id(raw.get('id', ''), '候选编号无效')
        if cid in seen:
            raise DomainError('invalid', '候选编号重复')
        seen.add(cid)
        prepared = {**raw, 'id': cid, 'identity': 'pending', 'condition': 'untested'}
        fields = validate_candidate(ctx, prepared, photos)
        rows.append({**fields, 'photos': json.loads(fields['photos']), 'id': cid,
                     'selected': False, 'saved': False, 'identity': 'pending'})
    if replacing:
        # A new alignment drops the previous photos, so notes and dismissal
        # records that named those photos cannot stay behind.
        conn.execute(
            '''UPDATE batches
               SET photos=?, location_id=?, status='ready', progress=?, candidates=?, note=?,
                   photo_notes='{}', dismissed_links='[]', version=version+1, updated_at=?
               WHERE id=?''',
            (json.dumps(photos), loc, len(photos), json.dumps(rows), note, now(), bid))
    else:
        conn.execute(
            '''INSERT INTO batches(id,photos,location_id,status,progress,candidates,created_at,updated_at,note,photo_notes)
               VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (bid, json.dumps(photos), loc, 'ready', len(photos), json.dumps(rows), now(), now(), note, '{}'))
    stored = get(conn, bid)
    result = public(conn, stored)
    result['seed_fingerprint'] = _remember_fingerprint(conn, bid)
    return result


class SeedCandidates(Command):
    """Create one ready review batch from prepared candidates, without queueing recognition."""

    fields = frozenset({
        'id', 'photos', 'location_id', 'note', 'candidates', 'replace_unsaved', 'seed_fingerprint',
    })
    kind = 'batch.seed'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        return write_seed(ctx, self.payload)


def retire_seed(ctx, batch_id):
    """Delete a supplement whose stored fingerprint still matches, or say why not."""
    bid = _batch_id(batch_id)
    row = ctx.conn.execute('SELECT * FROM batches WHERE id=?', (bid,)).fetchone()
    if row is None:
        return {'id': bid, 'retired': False, 'reason': 'missing'}
    reason = _retire_block(ctx.conn, row)
    if reason:
        ctx.record_event('live.backfill.seed_kept', batch_id=bid, reason=reason)
        return {'id': bid, 'retired': False, 'reason': reason}
    ctx.conn.execute('DELETE FROM batches WHERE id=?', (bid,))
    ctx.record_event('live.backfill.seed_retired', batch_id=bid)
    return {'id': bid, 'retired': True}


class RetireUnsavedSeed(Command):
    """Remove a supplement batch that backfill itself wrote and nobody has edited."""

    fields = frozenset({'id', 'fingerprint'})
    kind = 'batch.seed_retire'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        return retire_seed(ctx, self.payload.get('id', ''))


def _retire_block(conn, row):
    if row['status'] != 'ready' or _feedback_busy(conn, row['id']):
        return 'busy'
    if _any_saved(row) or conn.execute(
            'SELECT 1 FROM candidate_merges WHERE batch_id=?', (row['id'],)).fetchone() is not None:
        return 'saved'
    if conn.execute('SELECT 1 FROM batch_feedback WHERE batch_id=?', (row['id'],)).fetchone() is not None:
        return 'draft'
    stored = _stored_fingerprint(conn, row['id'])
    if not stored or stored != seed_fingerprint(row):
        return 'draft'
    return ''


def note_kept_seed(ctx, batch_id, base_note):
    """Append the keep-note when a later alignment still finds saved candidates."""
    bid = _batch_id(batch_id)
    row = ctx.conn.execute('SELECT * FROM batches WHERE id=?', (bid,)).fetchone()
    if row is None or not _any_saved(row):
        return {'noted': False}
    note = row['note'] or ''
    if KEPT_SEED_NOTE in note:
        return {'noted': True}
    base = base_note or ''
    if note != base:
        return {'noted': False, 'reason': 'saved'}
    updated = base + '\n' + KEPT_SEED_NOTE
    if len(updated) > NOTE_LIMIT:
        return {'noted': False, 'reason': 'saved'}
    ctx.conn.execute(
        'UPDATE batches SET note=?, version=version+1, updated_at=? WHERE id=?',
        (updated, now(), bid))
    return {'noted': True}


class NoteKeptSeed(Command):
    """Mark a supplement that still holds saved candidates after a later alignment."""

    fields = frozenset({'id', 'note'})
    kind = 'batch.seed_note'
    required_operation = False
    receipted = False

    def _execute(self, ctx):
        return note_kept_seed(ctx, self.payload.get('id', ''), self.payload.get('note') or '')


class GiveFeedback(Command):
    fields = frozenset(('version', 'candidate_ids', 'opinion'))
    kind = 'batch.feedback'

    def _execute(self, ctx):
        conn, bid, body = ctx.conn, self.target, self.payload
        opinion, ids, jid = body.get('opinion'), body.get('candidate_ids'), ctx._operation_id
        if not isinstance(opinion, str) or not opinion.strip() or len(opinion) > 2000:
            raise DomainError('invalid', '请填写修改意见（最多2000字）')
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) for i in ids) or len(ids) != len(set(ids)):
            raise DomainError('invalid', '请选择要重新整理的物品')
        # Backward compatibility for feedback jobs created before operation receipts.
        old = conn.execute('SELECT * FROM batch_feedback WHERE id=?', (jid,)).fetchone()
        if old:
            if old['batch_id'] != bid or json.loads(old['candidate_ids']) != ids or old['opinion'] != opinion.strip():
                raise DomainError('operation_reused', '操作编号已使用')
            result = public(conn, get(conn, bid))
            result['job'] = job_ref('feedback', old)
            return result
        batch = public(conn, get(conn, bid))
        if batch['status'] != 'ready':
            raise DomainError('busy' if batch['status'] in ('queued', 'running') else 'invalid_state', '整理结果已更新，请关闭后重新打开')
        operations._expect_version(batch['version'], body.get('version'), '整理结果已更新，请关闭后重新打开')
        if any(job['status'] in ('queued', 'running') for job in batch['feedback']):
            raise DomainError('busy', '这组物品正在重新整理，请稍后')
        rows = [row for row in batch['candidates'] if row['id'] in ids]
        if len(rows) != len(ids) or any(row['saved'] for row in rows):
            raise DomainError('invalid', '只能重新整理未入库物品')
        if any(all(photo in batch['existing_links'] for photo in row['photos']) for row in rows):
            raise DomainError('already_linked', '照片已在库存，请打开已有物品')
        conn.execute("UPDATE batch_feedback SET status='superseded' WHERE batch_id=? AND status='failed' AND candidate_ids=?", (bid, json.dumps(ids)))
        conn.execute('INSERT INTO batch_feedback VALUES(?,?,?,?,?,?,?,?,?,?)', (jid, bid, json.dumps(ids), opinion.strip(), 'queued', json.dumps(rows), None, None, now(), now()))
        conn.execute('UPDATE batches SET version=version+1,updated_at=? WHERE id=?', (now(), bid))
        ctx._notify('batches')
        result = public(conn, get(conn, bid))
        result['job'] = {'kind': 'feedback', 'id': jid, 'status': 'queued'}
        return operations.Result(result, status=202)


def review_candidate(conn, batch_id, candidate_id):
    batch = public(conn, get(conn, batch_id))
    candidate = next((row for row in batch['candidates'] if row['id'] == candidate_id and not row['saved']), None)
    if candidate is None:
        raise DomainError('not_found', '候选不存在或已经入库')
    return batch, candidate


def candidate_duplicates(conn, batch_id, candidate_id, photo_directory=None, *, item_id=None):
    from inventory.items.service import candidate_duplicates as find, candidate_merge_plan
    batch, candidate = review_candidate(conn, batch_id, candidate_id)
    result = {'batch_id': batch_id, 'candidate_id': candidate_id, 'version': batch['version']}
    if item_id is not None:
        result['merge_plan'] = candidate_merge_plan(conn, candidate, item_id, photo_directory)
    else:
        result['matches'] = find(conn, candidate, photo_directory)
    return result


def _expect_reviewable(batch, version):
    operations._expect_version(batch['version'], version, '批次已更新，请重新核对', strict=True)
    if batch['status'] != 'ready' or any(job['status'] in ('queued', 'running') for job in batch['feedback']):
        raise DomainError('busy', '请等待整理完成或转为手动整理')


class RegroupCandidates(Command):
    """Explicit grouping retains trusted provenance; model output never controls it."""
    kind = 'batch.regroup'
    fields = frozenset(('version', 'action', 'candidate_ids'))

    def _execute(self, ctx):
        batch = public(ctx.conn, get(ctx.conn, self.target))
        _expect_reviewable(batch, self.payload.get('version'))
        action, ids = self.payload.get('action'), self.payload.get('candidate_ids')
        if (action not in ('merge', 'split') or not isinstance(ids, list)
                or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids)
                or (len(ids) < 2 if action == 'merge' else len(ids) != 1)):
            raise DomainError('invalid', '请选择合并或拆分的候选')
        by_id = {row['id']: row for row in batch['candidates'] if not row['saved']}
        if set(ids) - by_id.keys():
            raise DomainError('invalid', '候选不存在或已经入库')
        sources = [by_id[i] for i in ids]
        if any(all(p in batch['existing_links'] for p in r['photos']) for r in sources):
            raise DomainError('already_linked', '照片已在库存，请打开已有物品')
        photos = list(dict.fromkeys(p for r in sources for p in r['photos']))
        if len(photos) > 8:
            raise DomainError('invalid', '合并后最多 8 张照片，请减少选择')
        lineage = list(dict.fromkeys(i for r in sources for i in r.get('source_candidate_ids', [r['id']])))
        history = []
        for row in sources:
            for entry in row.get('feedback_history', []):
                if entry not in history:
                    history.append(entry)
        result = {**sources[0], 'photos': photos, 'quantity': None, 'precision': 'unknown',
                  'quantity_locked': True, 'quantity_evidence': [], 'source_candidate_ids': lineage,
                  'feedback_history': history, 'selected': False}
        if action == 'merge':
            result['notes'] = '\n\n'.join(dict.fromkeys(r['notes'] for r in sources if r['notes']))[:5000]
            from inventory.items.service import bound_assessments
            result['photo_assessments'] = bound_assessments(
                [a for r in sources for a in r.get('photo_assessments', [])], photos)
            rows = [r for r in batch['candidates'] if r['id'] not in ids] + [result]
        else:
            result.update(id=str(uuid.uuid4()), name=(result['name'][:146] + '（拆分）'))
            # Both halves have ambiguous quantities after a split, even on one photo.
            sources[0].update(quantity=None, precision='unknown', quantity_locked=True,
                              quantity_evidence=[], source_candidate_ids=lineage)
            rows = batch['candidates'] + [result]
        if len(rows) > 240:
            raise DomainError('invalid', '最多 240 个候选')
        ctx.conn.execute('UPDATE batches SET candidates=?,version=version+1,updated_at=? WHERE id=?',
                         (json.dumps(rows), now(), self.target))
        return public(ctx.conn, get(ctx.conn, self.target))


class DismissLinked(Command):
    """Dismiss a review entry only; inventory, batch photos and files remain intact."""
    kind = 'batch.dismiss_linked'
    fields = frozenset(('version', 'candidate_id', 'item_id', 'photos'))

    def _execute(self, ctx):
        batch = public(ctx.conn, get(ctx.conn, self.target))
        _expect_reviewable(batch, self.payload.get('version'))
        cid = self.payload.get('candidate_id')
        if cid is not None:
            row = next((r for r in batch['candidates'] if r['id'] == cid and not r['saved']), None)
            if row is None or not row['photos'] or not all(batch['existing_links'].get(p) for p in row['photos']):
                raise DomainError('invalid', '只能移除全部照片已在库存的候选')
            photos = row['photos']
            batch['candidates'].remove(row)
            pairs = [{'photo_id': p, 'item_id': item['id']} for p in photos for item in batch['existing_links'][p]]
        else:
            photos, item_id = self.payload.get('photos'), self.payload.get('item_id')
            covered = {p for r in batch['candidates'] if not r['saved'] for p in r['photos']}
            if (not isinstance(photos, list) or not photos or any(not isinstance(p, str) for p in photos)
                    or any(p in covered or not any(i['id'] == item_id for i in batch['existing_links'].get(p, [])) for p in photos)):
                raise DomainError('invalid', '只能移除批次中的在库关联')
            pairs = [{'photo_id': p, 'item_id': item_id} for p in photos]
        dismissed = batch['dismissed_links']
        for pair in pairs:
            if pair not in dismissed:
                dismissed.append(pair)
        ctx.conn.execute('UPDATE batches SET candidates=?,dismissed_links=?,version=version+1,updated_at=? WHERE id=?',
                         (json.dumps(batch['candidates']), json.dumps(dismissed), now(), self.target))
        return public(ctx.conn, get(ctx.conn, self.target))


class MergeCandidate(Command):
    kind = 'batch.merge_candidate'
    fields = frozenset(('version', 'candidate_id', 'item_id', 'item_version', 'attribute_version',
                        'quantity_mode', 'photos', 'choices', 'reason'))

    def _execute(self, ctx):
        from inventory.items.service import merge_candidate
        batch, candidate = review_candidate(ctx.conn, self.target, self.payload.get('candidate_id'))
        _expect_reviewable(batch, self.payload.get('version'))
        validate_candidate(ctx, candidate, batch['photos'])
        reason = operations._reason(ctx, self.payload.get('reason'))
        source = f'合并自批次 {batch["id"]} 候选 {candidate["id"]}'
        reason = reason[:100] + ' · ' + source
        result = merge_candidate(ctx, candidate, self.payload, reason=reason)
        merge_id = ctx._operation_id
        candidate.update(saved=True, selected=False, merged_into=result['item']['id'], merge_id=merge_id)
        ctx.conn.execute('UPDATE batches SET candidates=?,version=version+1,updated_at=? WHERE id=?',
                         (json.dumps(batch['candidates']), now(), batch['id']))
        ctx.conn.execute('''INSERT INTO candidate_merges(id,batch_id,candidate_id,item_id,history_id,
                         attribute_history_id,item_version,attribute_version,created_at) VALUES(?,?,?,?,?,?,?,?,?)''',
                         (merge_id, batch['id'], candidate['id'], result['item']['id'], result['history_id'],
                          result['attribute_history_id'], result['item']['version'], result['attribute_version'], now()))
        return {**result, 'merge_id': merge_id, 'batch_id': batch['id'], 'candidate_id': candidate['id'],
                'version': batch['version'] + 1}


def merge_record(conn, merge_id):
    record = conn.execute('SELECT * FROM candidate_merges WHERE id=?', (merge_id,)).fetchone()
    if record is None:
        raise DomainError('not_found', '合并记录不存在')
    return {**dict(record), 'version': get(conn, record['batch_id'])['version']}


class RevertCandidateMerge(Command):
    kind = 'batch.revert_merge'
    fields = frozenset(('version', 'reason'))

    def _execute(self, ctx):
        from inventory.items.service import revert_candidate_merge
        record = merge_record(ctx.conn, self.target)
        if record['reverted']:
            raise DomainError('invalid_state', '这次合并已经撤销')
        batch = public(ctx.conn, get(ctx.conn, record['batch_id']))
        _expect_reviewable(batch, self.payload.get('version'))
        candidate = next((row for row in batch['candidates'] if row.get('merge_id') == record['id']), None)
        if candidate is None or candidate.get('merged_into') != record['item_id']:
            raise DomainError('invalid_state', '候选关联已经变化，不能撤销')
        reason = operations._reason(ctx, self.payload.get('reason'))
        result = revert_candidate_merge(ctx, record, reason=reason[:190] + ' · 撤销合并 ' + record['id'])
        candidate.update(saved=False, selected=False)
        candidate.pop('merged_into', None)
        candidate.pop('merge_id', None)
        ctx.conn.execute('UPDATE batches SET candidates=?,version=version+1,updated_at=? WHERE id=?',
                         (json.dumps(batch['candidates']), now(), batch['id']))
        ctx.conn.execute('UPDATE candidate_merges SET reverted=1,undo_attribute_history_id=? WHERE id=?',
                         (result['undo_attribute_history_id'], record['id']))
        return {'item': result['item'], 'merge_id': record['id'], 'batch_id': batch['id'],
                'candidate_id': candidate['id'], 'version': batch['version'] + 1, 'reverted': True}


def merge_attribute_history(conn, item_id):
    """Read-only merge boundaries for the item domain's snapshot-undo guard."""
    rows = conn.execute('SELECT attribute_history_id,undo_attribute_history_id FROM candidate_merges WHERE item_id=?', (item_id,))
    return [value for row in rows for value in row if value is not None]


def finish_feedback(ctx, job, new):
    """Publish validated feedback suggestions inside the runner completion transaction."""
    from inventory.items.service import bound_assessments
    conn = ctx.conn
    batch = public(conn, get(conn, job['batch_id']))
    ids = json.loads(job['candidate_ids'])
    checked, _ = validate_candidates(ctx, batch, [r for r in batch['candidates'] if r['id'] not in ids] + new)
    for row in checked:
        match = next((n for n in new if n['id'] == row['id']), None)
        if match:
            row['photo_assessments'] = bound_assessments(match.get('photo_assessments'), row['photos'])
            for key in ('feedback_history', 'quantity_locked', 'quantity_evidence', 'attributes', 'source_candidate_ids'):
                if key in match:
                    row[key] = match[key]
    conn.execute('UPDATE batches SET candidates=?,version=version+1,updated_at=? WHERE id=?',
                 (json.dumps(checked), now(), job['batch_id']))
