"""Photo batches are review workspaces; only an explicit commit creates inventory."""
import json
from pathlib import Path
from attributes import accept_extraction
from inventory.items.attribute_schema import ITEM_TYPE, mask_agent_batch, suggest_item_type
from categories import normalize_model_result
from flask import jsonify, request
from inventory.activity import event as activity_event
from inventory.models.errors import ModelError
from inventory.jobs import JobKind, JobResult, Retry
from inventory.models.vision import complete_json, record_model_output
from inventory.batches.prompt import PROMPT, PHOTO_PROMPT, NOTE_PROMPT, NOTE_REMINDER, SPLIT_FEEDBACK, grouping_prompt
from inventory.operations import apply
from inventory.values import identifier
from inventory.items.completion import normalize_assessments
from inventory.batches import service as batch_service
from operation_http import context as operation_context, response as operation_response
from operation_http import json_body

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
    if not document.get(ITEM_TYPE):
        suggested = suggest_item_type(row.get('category') or '', name=row.get('name') or '',
                                      model=row.get('model') or '', document=document)
        if suggested:
            document = {**document, ITEM_TYPE: suggested}
    if document['capabilities'] or document['parameters'] or document.get(ITEM_TYPE):
        row['attributes'] = document
    return row


def split_photo(path):
    return recognize_groups([path])


def install(app, validate_item, item_dict, now):

    def public(row):
        return batch_service.public(app.db(), row)

    def get(bid):
        return batch_service.get(app.db(), bid)

    def grouped_candidates(paths, batch, feedback=None, originals=None, retained=()):
        context=dict(batch=batch,photos=[p.name for p in paths],originals=originals,
                     used_quotes=[key for r in retained for key in r.get('quantity_evidence',[])])
        return recognize_groups(paths, feedback, originals, **recognition_notes(batch),
                                normalization=context, ctx=operation_context())

    def for_actor(payload):
        return mask_agent_batch(payload) if operation_context().actor == 'mcp' else payload

    @app.get('/api/batches')
    def listing():
        return jsonify([for_actor(public(r)) for r in app.db().execute('SELECT * FROM batches ORDER BY created_at DESC')])

    @app.get('/api/batches/<bid>')
    def detail(bid):
        return jsonify(for_actor(public(get(bid))))

    @app.post('/api/batches')
    def create():
        ctx = operation_context()
        command = batch_service.AgentCollectBatch if ctx.actor == 'mcp' else batch_service.CollectBatch
        payload = json_body() if ctx.actor == 'mcp' else request.get_json() or {}
        return operation_response(apply(ctx, command(payload)))

    app.wake_batches = lambda: app.jobs.notify('batch')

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
        ctx = operation_context()
        command = batch_service.CommitCandidates if ctx.actor == 'mcp' else batch_service.CommitBatch
        payload = json_body() if ctx.actor == 'mcp' else request.get_json() or {}
        target = identifier(bid) if ctx.actor == 'mcp' else bid
        return operation_response(apply(ctx, command(payload, target=target)))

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

    def feedback_photos(job):
        return list(dict.fromkeys(p for row in json.loads(job['source']) for p in row['photos']))

    def process_feedback(job):
        source = json.loads(job['source'])
        photos = feedback_photos(job)
        batch = public(get(job['batch_id']))
        retained = [r for r in batch['candidates'] if r['id'] not in json.loads(job['candidate_ids'])]
        rows = grouped_candidates([app.config['DATA_DIR'] / 'photos' / p for p in photos],
                                  batch, job['opinion'], source, retained)
        new = []
        history = [h for r in source for h in r.get('feedback_history', [])]
        share_note = _share_attribute_note(rows, len(retained))
        for r in rows:
            linked = [photos[i - 1] for i in r['photo_indices']]
            entry = recognized_candidate(r, batch, linked, source[0]['location_id'],
                                         share_note=share_note and not r.get('ungrouped'))
            entry['feedback_history'] = history + [{'opinion': job['opinion'],
                'before': [v['name'] for v in source], 'created_at': job['created_at']}]
            new.append(entry)
        if not new or len(new) > 240:
            raise ValueError('empty')
        return JobResult(values={'result': json.dumps(new)},
                         publish=lambda conn, current: batch_service.finish_feedback(operation_context(), current, new))

    def process_batch(job):
        activity_event(app.config['DATA_DIR'], 'batch.recognize.start', batch_id=job['id'])
        try:
            current = public(job)
            photos = [p for p in current['photos'][current['progress']:] if p not in current['existing_links']]
            paths = [app.config['DATA_DIR'] / 'photos' / p for p in photos]
            rows = (grouped_candidates(paths, current, SPLIT_FEEDBACK, [{'name': '已有库存集合'}], current['candidates'])
                    if current.get('source_item_id') else grouped_candidates(paths, current, retained=current['candidates'])) if photos else []
            if photos and not rows:
                raise ValueError('empty grouping')
            candidates = []
            share_note = _share_attribute_note(rows, len(current['candidates']))
            for r in rows:
                linked = [photos[i - 1] for i in r['photo_indices']]
                candidates.append(recognized_candidate(r, current, linked, current['location_id'],
                                  share_note=share_note and not r.get('ungrouped')))
            activity_event(app.config['DATA_DIR'], 'batch.recognize.end',
                           batch_id=job['id'], candidates=len(candidates))
            return JobResult(publish=lambda conn, current: {
                'progress': len(json.loads(current['photos'])),
                'candidates': json.dumps(json.loads(current['candidates']) + candidates), 'retry_at': None})
        except Exception as exc:
            activity_event(app.config['DATA_DIR'], 'batch.recognize.fail',
                           batch_id=job['id'], error=type(exc).__name__)
            raise

    app.jobs.register(JobKind('feedback', 'model', process_feedback, photos=feedback_photos, priority=0))
    app.jobs.register(JobKind('batch', 'model', process_batch,
        photos=lambda job: json.loads(job['photos'])[job['progress']:],
        retry=Retry(max_attempts=3, delays=(5, 15)), priority=10))
    app.run_batch_job = lambda: app.jobs.run_one(('feedback', 'batch'))
