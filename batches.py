"""Photo batches are review workspaces; only an explicit commit creates inventory."""
import json
import threading
import time
from pathlib import Path
from attributes import accept_extraction
from categories import normalize_model_result
from flask import jsonify, request
from inventory.models.errors import ModelError, encode_failure
from inventory.models.vision import complete_json, record_model_output
from inventory.batches.prompt import PROMPT, PHOTO_PROMPT, NOTE_PROMPT, NOTE_REMINDER, SPLIT_FEEDBACK, grouping_prompt
from inventory.operations import apply
from web.errors import log_exception
from inventory.items.completion import normalize_assessments, bound_assessments
from inventory.batches import service as batch_service
from operation_http import context as operation_context, response as operation_response

NOTE_LIMIT = 1000
NOTES_TOTAL_LIMIT = 3000


from inventory.batches.candidates import (NOTE_START, NOTE_END, without_source_notes,
    note_sources, quantity_from_notes, default_unit, normalize_quantity, candidate_notes,
    candidate, recognized_candidate)


def batch_output_budget(photo_count, candidate_count=0):
    """Estimate two objects per photo (or the known feedback candidates).

    Allow 400 tokens per identity and 100 per photo observation, with up to
    eight linked views per candidate. The floor handles a crowded single photo;
    the cap bounds dense 20-photo batches. Truncation is reported explicitly.
    """
    photos = min(20, max(1, photo_count))
    candidates = min(40, max(4, photos * 2, candidate_count))
    estimate = 1000 + candidates * (400 + min(photos, 8) * 100) + photos * 150
    return min(24000, max(6000, estimate))


def recognize_groups(paths, feedback=None, originals=None, *, note='', photo_notes=None, normalization=None, ctx=None):
    ctx = ctx if ctx is not None else operation_context()
    prompt = grouping_prompt(paths, feedback, originals, note=note, photo_notes=photo_notes)
    value = complete_json(ctx, paths, prompt, batch_output_budget(len(paths), len(originals or [])))
    note = note if note.strip() else ''
    context=normalization or dict(batch=dict(note=note,photo_notes=photo_notes or {}),photos=[Path(p).name for p in paths],originals=originals)
    try:rows,problems=normalize_groups(value,len(paths),**context)
    except ValueError:
        record_model_output(ctx,paths,'no item list',value);raise ModelError('invalid_output') from None
    normalized=[r if r.get('ungrouped') else normalize_model_result(r, 'notes', TEXT_LIMITS) for r in rows]
    if normalized != rows:problems.append('分类归一或文本截断')
    photo_names=list(context.get('photos') or [])
    batch_notes=context.get('batch') or {}
    grouped=sum(1 for r in normalized if isinstance(r, dict) and not r.get('ungrouped'))
    # A batch-wide note is shared text. It can ground attributes only for a single item.
    shared_note=batch_notes.get('note', '') if grouped == 1 else ''
    normalized=[_accept_row_attributes(r, batch_notes, photo_names, note='' if r.get('ungrouped') else shared_note) for r in normalized]
    if problems:record_model_output(ctx,paths,'; '.join(problems),value)
    if not any(not r.get('ungrouped') for r in rows):raise ModelError('invalid_output')
    return normalized

TEXT_LIMITS = {'name':150, 'model':150, 'category':80, 'notes':1000}
UNGROUPED_NOTE='自动整理没有把这些照片归入任何物品，请核对后拆分，或填写修改意见合并到其他条目。'

def recognition_notes(batch):
    # Keep the old recognizer interface for clients without notes.
    notes={}
    if batch.get('note','').strip():notes['note']=batch['note']
    photo_notes={p:v for p,v in batch.get('photo_notes',{}).items() if v.strip()}
    if photo_notes:notes['photo_notes']=photo_notes
    return notes


def normalize_groups(value, count, *, batch=None, photos=None, used_quotes=None, originals=None):
    """Keep every usable group; photos no group covers become explicit ungrouped rows, never one row per photo."""
    rows=value.get('items') if isinstance(value,dict) else value
    if not isinstance(rows,list):raise ValueError('no item list')
    kept=[];problems=[] if isinstance(value,dict) else ['外层是数组']
    used_quotes=set() if used_quotes is None else set(used_quotes)
    if len(rows)>40:problems.append(f'{len(rows)} 条超过 40 条上限');rows=rows[:40]
    for n,r in enumerate(rows,1):
        indices=r.get('photo_indices') if isinstance(r,dict) else None
        if not isinstance(indices,list):problems.append(f'第{n}条缺少照片编号');continue
        valid=list(dict.fromkeys(i for i in indices if type(i) is int and 1<=i<=count))
        if len(valid)!=len(indices):problems.append(f'第{n}条有无效或重复照片编号')
        if not 1<=len(valid)<=8:problems.append(f'第{n}条照片数为 {len(valid)}，已丢弃');continue
        # Raw model fields never cross this boundary. Only a grounded extraction is retained.
        quantity=normalize_quantity(r,batch,[photos[i-1] for i in valid],originals or [],used_quotes) if batch is not None else {}
        extra={'attributes':r['attributes']} if isinstance(r.get('attributes'),dict) else {}
        if photos:
            assessments = [p for p in normalize_assessments(r.get('photo_assessments'), photos)
                           if p['photo_id'] in [photos[i-1] for i in valid]]
            if assessments:
                extra['photo_assessments'] = assessments
        kept.append({**{k:(r[k] if isinstance(r.get(k),str) else '') for k in TEXT_LIMITS},**quantity,'photo_indices':valid,**extra})
    covered={i for r in kept for i in r['photo_indices']}
    missing=[i for i in range(1,count+1) if i not in covered]
    if missing:problems.append(f'照片 {missing} 未被归组')
    for i in range(0,len(missing),8):
        row=dict(name='未分组照片',model='',category='',notes=UNGROUPED_NOTE,photo_indices=missing[i:i+8],ungrouped=True)
        if batch is not None:row.update(normalize_quantity(row,batch,[photos[j-1] for j in row['photo_indices']],originals or [],used_quotes))
        kept.append(row)
    return kept,problems

def _share_attribute_note(rows, others=0):
    """The batch note can ground attributes only when it belongs to one item."""
    grouped = sum(1 for row in rows if isinstance(row, dict) and not row.get('ungrouped'))
    return others == 0 and grouped == 1


def _accept_row_attributes(row, batch, photo_names, *, note=''):
    raw = row.pop('attributes', None) if isinstance(row, dict) else None
    if not isinstance(row, dict) or row.get('ungrouped') or not isinstance(raw, dict):
        return row
    photos = [photo_names[i - 1] for i in row.get('photo_indices', [])
              if type(i) is int and 1 <= i <= len(photo_names)]
    document = accept_extraction(row.get('category') or '', raw, note=note,
                                 photo_notes=batch.get('photo_notes'), photos=photos)
    if document['capabilities'] or document['parameters']:
        row['attributes'] = document
    return row


def split_photo(path):
    return recognize_groups([path])


def install(app, validate_item, item_dict, now):
    wake=threading.Event()

    def public(row):
        return batch_service.public(app.db(), row)

    def get(bid):
        return batch_service.get(app.db(), bid)

    def grouped_candidates(paths, batch, feedback=None, originals=None, retained=()):
        context=dict(batch=batch,photos=[p.name for p in paths],originals=originals,
                     used_quotes=[key for r in retained for key in r.get('quantity_evidence',[])])
        return recognize_groups(paths, feedback, originals, **recognition_notes(batch),
                                normalization=context, ctx=operation_context())

    @app.get('/api/batches')
    def listing():
        return jsonify([public(r) for r in app.db().execute('SELECT * FROM batches ORDER BY created_at DESC')])

    @app.get('/api/batches/<bid>')
    def detail(bid):return jsonify(public(get(bid)))

    @app.post('/api/batches')
    def create():
        return operation_response(apply(operation_context(), batch_service.CollectBatch(request.get_json() or {})))

    app.wake_batches = wake.set

    @app.post('/api/batches/<bid>/retry')
    def retry_batch(bid):
        return operation_response(apply(operation_context(), batch_service.RetryBatch({}, target=bid)))

    @app.post('/api/batches/<bid>/manual')
    def manual(bid):
        return operation_response(apply(operation_context(), batch_service.ManualBatch({}, target=bid)))

    @app.put('/api/batches/<bid>')
    def save_draft(bid):
        return operation_response(apply(operation_context(), batch_service.SaveDraft(request.get_json() or {}, target=bid)))

    @app.post('/api/batches/<bid>/commit')
    def commit(bid):
        return operation_response(apply(operation_context(), batch_service.CommitBatch(request.get_json() or {}, target=bid)))

    @app.get('/api/batches/<bid>/candidates/<cid>/duplicates')
    def duplicates(bid, cid):
        return jsonify(batch_service.candidate_duplicates(app.db(), bid, cid,
                       app.config['DATA_DIR'] / 'photos', item_id=request.args.get('item_id')))

    @app.post('/api/batches/<bid>/merge')
    def merge_candidate(bid):
        return operation_response(apply(operation_context(), batch_service.MergeCandidate(request.get_json() or {}, target=bid)))

    @app.get('/api/candidate-merges/<merge_id>')
    def candidate_merge(merge_id):
        return jsonify(batch_service.merge_record(app.db(), merge_id))

    @app.post('/api/candidate-merges/<merge_id>/revert')
    def revert_candidate_merge(merge_id):
        return operation_response(apply(operation_context(), batch_service.RevertCandidateMerge(request.get_json() or {}, target=merge_id)))

    @app.post('/api/batches/<bid>/feedback')
    def feedback(bid):
        return operation_response(apply(operation_context(), batch_service.GiveFeedback(request.get_json() or {}, target=bid)))

    @app.post('/api/batches/<bid>/regroup')
    def regroup(bid):
        return operation_response(apply(operation_context(), batch_service.RegroupCandidates(request.get_json() or {}, target=bid)))

    @app.post('/api/batches/<bid>/dismiss-linked')
    def dismiss_linked(bid):
        return operation_response(apply(operation_context(), batch_service.DismissLinked(request.get_json() or {}, target=bid)))

    def run_feedback():
        with app.app_context():
            conn=app.db()
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                job=conn.execute("SELECT * FROM batch_feedback WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
                if not job:return False
                conn.execute("UPDATE batch_feedback SET status='running',updated_at=? WHERE id=?",(now(),job['id']))
            source=json.loads(job['source']);photos=list(dict.fromkeys(p for r in source for p in r['photos']))
            try:
                batch=public(get(job['batch_id']))
                retained=[r for r in batch['candidates'] if r['id'] not in json.loads(job['candidate_ids'])]
                rows=grouped_candidates([app.config['DATA_DIR']/'photos'/p for p in photos],batch,job['opinion'],source,retained)
                new=[]
                history=[h for r in source for h in r.get('feedback_history',[])]
                share_note=_share_attribute_note(rows, len(retained))
                for r in rows:
                    indices=r['photo_indices'];linked=[photos[i-1] for i in indices]
                    entry=recognized_candidate(r,batch,linked,source[0]['location_id'], share_note=share_note and not r.get('ungrouped'))
                    entry['feedback_history']=history+[{'opinion':job['opinion'],'before':[v['name'] for v in source],'created_at':job['created_at']}]
                    new.append(entry)
                if not new or len(new)>240:raise ValueError('empty')
                with conn:
                    conn.execute('BEGIN IMMEDIATE');b=public(get(job['batch_id']))
                    checked,_=batch_service.validate_candidates(operation_context(), b,[r for r in b['candidates'] if r['id'] not in json.loads(job['candidate_ids'])]+new)
                    # Preserve trusted provenance generated by the worker, never client-supplied history.
                    for r in checked:
                        match=next((n for n in new if n['id']==r['id']),None)
                        if match:
                            r['photo_assessments'] = bound_assessments(match.get('photo_assessments'), r['photos'])
                            for key in ('feedback_history','quantity_locked','quantity_evidence','attributes','source_candidate_ids'):
                                if key in match:r[key]=match[key]
                    conn.execute('UPDATE batches SET candidates=?,version=version+1,updated_at=? WHERE id=?',(json.dumps(checked),now(),job['batch_id']))
                    conn.execute("UPDATE batch_feedback SET status='ready',result=?,updated_at=? WHERE id=?",(json.dumps(new),now(),job['id']))
            except Exception as exc:
                with conn:
                    conn.execute("UPDATE batch_feedback SET status='failed',error=?,updated_at=? WHERE id=?",(encode_failure(exc, feedback=True),now(),job['id']))
        return True

    def run_one():
        if run_feedback():return True
        with app.app_context():
            conn=app.db()
            with conn:
                conn.execute('BEGIN IMMEDIATE');job=None
                for r in conn.execute("SELECT * FROM batches WHERE status='queued' OR (status='retrying' AND retry_at<=?) ORDER BY created_at",(time.time(),)).fetchall():
                    remaining=json.loads(r['photos'])[r['progress']:]
                    states=[conn.execute('SELECT status FROM photo_jobs WHERE id=?',(p,)).fetchone() for p in remaining]
                    if not any(state and state['status'] in ('queued','running') for state in states):job=r;break
                if not job:return False
                conn.execute("UPDATE batches SET status='running',attempts=attempts+1,retry_at=NULL,version=version+1 WHERE id=?",(job['id'],))
            current=public(job)
            photos=[p for p in current['photos'][current['progress']:] if p not in current['existing_links']]
            try:
                paths=[app.config['DATA_DIR']/'photos'/p for p in photos]
                rows=(grouped_candidates(paths,current,SPLIT_FEEDBACK,[{'name':'已有库存集合'}],current['candidates']) if current.get('source_item_id') else grouped_candidates(paths,current,retained=current['candidates'])) if photos else []
                if photos and not rows:raise ValueError('empty grouping')
                candidates=[]
                share_note=_share_attribute_note(rows, len(current['candidates']))
                for r in rows:
                    linked=[photos[i-1] for i in r['photo_indices']]
                    candidates.append(recognized_candidate(r,current,linked,current['location_id'], share_note=share_note and not r.get('ungrouped')))
            except Exception as exc:
                # Keep raw exception text out of the UI and logs (may include model URLs).
                error=encode_failure(exc)
                log_exception(app.logger, 'Batch recognition failed', exc)
                with conn:
                    conn.execute('BEGIN IMMEDIATE');current=public(get(job['id']))
                    if current['status']!='running':return True
                    attempts=current['attempts'];retrying=attempts<3 and not isinstance(exc,FileNotFoundError) and getattr(exc,'retryable',True)
                    conn.execute("UPDATE batches SET status=?,retry_at=?,error=?,version=version+1,updated_at=? WHERE id=?",
                        ('retrying' if retrying else 'failed',time.time()+[5,15][attempts-1] if retrying else None,error,now(),job['id']))
                return True
            with conn:
                conn.execute('BEGIN IMMEDIATE');current=public(get(job['id']))
                if current['status']!='running':return True
                candidates=current['candidates']+candidates
                conn.execute("UPDATE batches SET status='ready',error=NULL,retry_at=NULL,progress=?,candidates=?,version=version+1,updated_at=? WHERE id=?",(len(current['photos']),json.dumps(candidates),now(),job['id']))
        return True

    def worker():
        while True:
            try:
                if run_one():
                    continue
            except Exception as exc:
                log_exception(app.logger, '批次 worker 执行失败，将在下一轮重试', exc)
            wake.wait(3)
            wake.clear()
    app.run_batch_job=run_one

    def start_jobs():
        with app.app_context(), app.db():
            app.db().execute("UPDATE batches SET status='queued' WHERE status='running'")
            app.db().execute("UPDATE batch_feedback SET status='queued' WHERE status='running'")
        if not app.testing:
            threading.Thread(target=worker,daemon=True,name='inventory-batches').start()

    if app.config['START_WORKERS']:
        start_jobs()
