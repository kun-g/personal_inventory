"""Durable recognition workers; prompts and transport live in inventory domains."""
import json
from attributes import accept_extraction, schema_for
from categories import normalize_model_result
from inventory.activity import event as activity_event
from inventory.items.completion import normalize_assessments
from inventory.items.prompt import attribute_prompt
from inventory.recognition.prompt import PROMPT, recognition_prompt
from inventory.models.errors import ModelError, MESSAGES, public_failure
from inventory.models.vision import complete_json, record_model_output
from inventory.jobs import JobKind, JobResult, job_ref
from inventory.recognition.service import enqueue_in_transaction
from web.errors import log_exception
from flask import jsonify
from operation_http import context as operation_context, json_body, response

PREVIEW_ERROR = MESSAGES['preview']


def recognize(paths, *, ctx=None):
    ctx = ctx if ctx is not None else operation_context()
    value = complete_json(ctx, paths, recognition_prompt(), 2600)
    limits = {'name':150, 'category':80, 'model':150, 'evidence':1500, 'uses':1500, 'uncertainty':1500, 'confidence':10}
    if not isinstance(value, dict) or any(not isinstance(value.get(k), str) for k in limits):
        record_model_output(ctx, paths, 'invalid_output', value)
        raise ModelError('invalid_output')
    if value['confidence'] not in ('low', 'medium', 'high'):
        record_model_output(ctx, paths, 'invalid_output', value)
        raise ModelError('invalid_output')
    result = normalize_model_result({k:value[k] for k in limits}, 'uncertainty', limits)
    assessments = normalize_assessments(value.get('photo_assessments'), [path.name for path in paths])
    if assessments:
        result['photo_assessments'] = assessments
    raw = value.get('attributes')
    if isinstance(raw, dict):
        document = accept_extraction(result['category'], raw)
        if document['capabilities'] or document['parameters']:
            result['attributes'] = document
    return result


def extract_attributes(paths, category, *, note='', photo_notes=None, photos=None, ctx=None):
    ctx = ctx if ctx is not None else operation_context()
    prompt = attribute_prompt(category, note=note, photo_notes=photo_notes, photos=photos)
    if not prompt:
        return {'capabilities': [], 'parameters': {}}
    return complete_json(ctx, paths, prompt, 800)


def install(app):
    def enqueue(item_id, retry=False):
        from inventory.items.service import QueueRecognition
        from inventory.operations import apply
        ctx = operation_context()
        return apply(ctx, QueueRecognition({'retry': retry}, target=item_id)).value

    def public(job):
        value = public_failure(job)
        value['job'] = job_ref('recognition', value)
        value.pop('photos', None)
        value['candidate'] = json.loads(value['candidate']) if value['candidate'] else None
        return value

    @app.post('/api/items/<item_id>/recognition')
    def start(item_id):
        from inventory.items.service import RequestRecognition
        from inventory.operations import apply
        from inventory.values import identifier
        ctx = operation_context()
        if ctx.actor == 'mcp':
            return response(apply(ctx, RequestRecognition(json_body(), target=identifier(item_id))))
        return jsonify(public(enqueue(item_id, retry=True))), 202

    @app.get('/api/items/<item_id>/recognition')
    def status(item_id):
        job = app.db().execute('SELECT * FROM recognition_jobs WHERE item_id=? ORDER BY rowid DESC LIMIT 1', (item_id,)).fetchone()
        return jsonify(public(job) if job else None)

    def process(job):
        paths = [app.config['DATA_DIR'] / 'photos' / p for p in json.loads(job['photos'])]
        if any(not path.is_file() for path in paths):
            raise FileNotFoundError()
        item_id = job['item_id'] if 'item_id' in job.keys() else job['id']
        activity_event(app.config['DATA_DIR'], 'item.recognize.start', item_id=item_id)
        try:
            ctx = operation_context()
            candidate = recognize(paths, ctx=ctx)
            if isinstance(candidate, dict) and 'attributes' not in candidate and schema_for(str(candidate.get('category') or '')):
                try:
                    raw = extract_attributes(paths, candidate['category'], ctx=ctx)
                    document = accept_extraction(candidate['category'], raw)
                    if document['capabilities'] or document['parameters']:
                        candidate = {**candidate, 'attributes': document}
                except Exception as exc:
                    log_exception(app.logger, '属性抽取失败', exc)
            name = candidate.get('name') if isinstance(candidate, dict) else ''
            activity_event(app.config['DATA_DIR'], 'item.recognize.end', item_id=item_id,
                           name=name if isinstance(name, str) else '')
        except Exception as exc:
            activity_event(app.config['DATA_DIR'], 'item.recognize.fail', item_id=item_id,
                           error=type(exc).__name__)
            raise
        return JobResult(values={'candidate': json.dumps(candidate, ensure_ascii=False) if candidate else None})

    app.jobs.register(JobKind('recognition', 'model', process,
                             photos=lambda job: json.loads(job['photos']), priority=10))
    app.enqueue_recognition = enqueue
    # Compatibility for old tests/adapters; new commands use the domain service.
    app.enqueue_recognition_in_transaction = lambda conn, item_id, retry=False: enqueue_in_transaction(
        conn, item_id, retry, model=app.model_context.model.name)
    app.wake_recognition = lambda: app.jobs.notify('recognition')
    app.run_recognition_job = lambda: app.jobs.run_one('recognition')
