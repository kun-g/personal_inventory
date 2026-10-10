"""Durable recognition workers; prompts and transport live in inventory domains."""
import json
import threading
import uuid
from datetime import datetime, timezone
from attributes import accept_extraction, schema_for
from categories import normalize_model_result
from inventory.items.completion import normalize_assessments
from inventory.items.prompt import attribute_prompt
from inventory.recognition.prompt import PROMPT, recognition_prompt
from inventory.models.errors import ModelError, MESSAGES, encode_failure, public_failure
from inventory.models.vision import complete_json, record_model_output
from inventory.errors import DomainError
from web.errors import log_exception
from flask import jsonify
from operation_http import context as operation_context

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
    stamp = lambda: datetime.now(timezone.utc).isoformat()
    wake = threading.Event()

    def enqueue_in_transaction(conn, item_id, retry=False):
        """Participates in the caller transaction; operations.apply owns commit and worker notification."""
        item = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if not item:
            raise DomainError('not_found', '物品不存在')
        if not json.loads(item['photos']):
            raise DomainError('invalid', '请先添加物品照片')
        existing = conn.execute("SELECT * FROM recognition_jobs WHERE item_id=? AND version=? AND status IN ('queued','running','ready') ORDER BY rowid DESC LIMIT 1", (item_id,item['version'])).fetchone()
        if existing and (not retry or existing['status'] in ('queued','running')):
            return dict(existing)
        job = dict(id=str(uuid.uuid4()),item_id=item_id,version=item['version'],photos=item['photos'],status='queued',candidate=None,error=None,model=app.model_context.model.name,created_at=stamp(),updated_at=stamp())
        conn.execute('INSERT INTO recognition_jobs VALUES(:id,:item_id,:version,:photos,:status,:candidate,:error,:model,:created_at,:updated_at)', job)
        return job

    def enqueue(item_id, retry=False):
        from inventory.context import Context
        from inventory.items.service import QueueRecognition
        from inventory.operations import apply
        ctx = Context(app.db(), enqueue_recognition=enqueue_in_transaction,
                      notifications={'recognition': wake.set})
        return apply(ctx, QueueRecognition({'retry': retry}, target=item_id)).value

    def public(job):
        value = public_failure(job)
        value.pop('photos', None)
        value['candidate'] = json.loads(value['candidate']) if value['candidate'] else None
        return value

    @app.post('/api/items/<item_id>/recognition')
    def start(item_id):
        return jsonify(public(enqueue(item_id, retry=True))), 202

    @app.get('/api/items/<item_id>/recognition')
    def status(item_id):
        job = app.db().execute('SELECT * FROM recognition_jobs WHERE item_id=? ORDER BY rowid DESC LIMIT 1', (item_id,)).fetchone()
        return jsonify(public(job) if job else None)

    def run_one():
        with app.app_context():
            conn = app.db()
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                job = None
                for candidate_job in conn.execute("SELECT * FROM recognition_jobs WHERE status='queued' ORDER BY rowid").fetchall():
                    states = [conn.execute('SELECT status FROM photo_jobs WHERE id=?', (p,)).fetchone() for p in json.loads(candidate_job['photos'])]
                    if not any(r and r['status'] in ('queued','running') for r in states):
                        job = candidate_job
                        break
                if not job:
                    return False
                conn.execute("UPDATE recognition_jobs SET status='running',updated_at=? WHERE id=?", (stamp(),job['id']))
            try:
                paths = [app.config['DATA_DIR'] / 'photos' / p for p in json.loads(job['photos'])]
                if any(not path.is_file() for path in paths):
                    raise FileNotFoundError()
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
                state, error = 'ready', None
            except Exception as exc:
                candidate, state = None, 'failed'
                error = encode_failure(exc)
            with conn:
                conn.execute('UPDATE recognition_jobs SET status=?,candidate=?,error=?,updated_at=? WHERE id=?',
                    (state,json.dumps(candidate,ensure_ascii=False) if candidate else None,error,stamp(),job['id']))
        return True

    def worker():
        while True:
            try:
                if run_one():
                    continue
            except Exception as exc:
                log_exception(app.logger, '识别 worker 执行失败，将在下一轮重试', exc)
            wake.wait(5)
            wake.clear()

    app.wake_recognition = wake.set
    app.enqueue_recognition = enqueue
    app.enqueue_recognition_in_transaction = enqueue_in_transaction
    app.run_recognition_job = run_one

    def start_jobs():
        with app.app_context(), app.db():
            app.db().execute("UPDATE recognition_jobs SET status='queued' WHERE status='running'")
        if not app.testing:
            threading.Thread(target=worker, daemon=True, name='inventory-vision').start()

    if app.config['START_WORKERS']:
        start_jobs()
