"""Additive HTTP endpoints for audited agent writes; existing API contracts stay intact."""
import hashlib
import json

from flask import abort, jsonify

from app import identifier, text


def agent_reason(value):
    reason = text(value, 250)
    if not reason:
        abort(400, '请填写修改原因')
    return text(reason if reason.startswith('[agent] ') else '[agent] ' + reason, 250)


def install(app, transaction_item, validate_item, item_dict, body, now):
    @app.get('/api/agent/operations/<operation_id>')
    def agent_operation(operation_id):
        """A receipt lets an HTTP client recover a lost response without a new version."""
        row = app.db().execute('SELECT kind,result FROM operations WHERE id=?',
                               (identifier(operation_id),)).fetchone()
        if not row:
            abort(404, '操作尚未提交')
        return jsonify(kind=row['kind'], result=json.loads(row['result']))

    @app.post('/api/agent/items')
    def agent_create_item():
        payload = body()
        item = transaction_item(app.db(), payload, validate_item(payload),
                                creation_reason=agent_reason(payload.get('reason', '')))
        if item['identity'] == 'pending':
            app.enqueue_recognition(item['id'])
        return jsonify(item), 201

    @app.post('/api/agent/batches/<batch_id>/commit')
    def agent_commit_candidates(batch_id):
        """Commit a reviewed subset atomically without changing the UI's draft API."""
        payload = body()
        batch_id = identifier(batch_id)
        operation_id = identifier(payload.get('operation_id'))
        reason = agent_reason(payload.get('reason', ''))
        ids = payload.get('candidate_ids')
        changes = payload.get('changes', {})
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            abort(400, '请选择不重复的候选编号')
        if not isinstance(changes, dict) or set(changes) - set(ids):
            abort(400, '只能修改本次选择的候选')
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = conn.execute('SELECT * FROM operations WHERE id=?', (operation_id,)).fetchone()
            if previous:
                if (previous['kind'], previous['item_id'], previous['payload_hash']) != ('agent_commit', batch_id, digest):
                    abort(409, '操作编号已用于其他修改')
                return jsonify(json.loads(previous['result']))
            # Reuse the existing public projection, including authoritative photo links.
            batch = app.view_functions['detail'](batch_id).get_json()
            if batch['status'] != 'ready' or payload.get('version') != batch['version']:
                abort(409, '请等待整理完成并重新读取批次版本')
            if any(job['status'] in ('queued', 'running') for job in batch['feedback']):
                abort(409, '这组物品正在重新整理，请稍后')
            rows = batch['candidates']
            if set(ids) - {row['id'] for row in rows if not row['saved']}:
                abort(400, '候选不存在或已经入库')
            allowed = {'name', 'location_id', 'quantity', 'precision', 'unit', 'category',
                       'model', 'condition', 'identity', 'notes', 'photos'}
            for row in rows:
                if row['id'] not in ids:
                    continue
                patch = changes.get(row['id'], {})
                if not isinstance(patch, dict) or set(patch) - allowed:
                    abort(400, '候选字段无效')
                fields = validate_item({**row, **patch})
                photos = json.loads(fields['photos'])
                if not photos or not set(photos).issubset(batch['photos']):
                    abort(400, '候选需关联本批次照片')
                if all(p in batch['existing_links'] for p in photos):
                    abort(409, '照片已关联库存，请打开已有物品，避免重复入库')
                names = ','.join(fields)
                slots = ','.join('?' for _ in fields)
                conn.execute(f'INSERT INTO items(id,{names},created_at,updated_at) VALUES(?,{slots},?,?)',
                             (row['id'], *fields.values(), now(), now()))
                item = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (row['id'],)).fetchone())
                conn.execute('INSERT INTO history(item_id,after_json,reason,created_at) VALUES(?,?,?,?)',
                             (row['id'], json.dumps(item), reason, now()))
                row.update(fields, photos=photos, saved=True, selected=False)
            conn.execute('UPDATE batches SET candidates=?,version=version+1,updated_at=? WHERE id=?',
                         (json.dumps(rows), now(), batch_id))
            result = app.view_functions['detail'](batch_id).get_json()
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'agent_commit', batch_id, digest, json.dumps(result), now()))
        return jsonify(result)

    @app.post('/api/items/<item_id>/revert')
    def revert_item(item_id):
        payload = body()
        item_id = identifier(item_id)
        operation_id = identifier(payload.get('operation_id'))
        reason = agent_reason(payload.get('reason', ''))
        history_id = payload.get('history_id')
        if type(history_id) is not int or history_id < 1:
            abort(400, '历史编号无效')
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = conn.execute('SELECT * FROM operations WHERE id=?', (operation_id,)).fetchone()
            if previous:
                if (previous['kind'], previous['item_id'], previous['payload_hash']) != ('revert', item_id, digest):
                    abort(409, '操作编号已用于其他修改')
                return jsonify(json.loads(previous['result']))
            current = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
            if not current:
                abort(404, '物品不存在')
            if payload.get('version') != current['version']:
                abort(409, '记录已被修改，请重新查看后撤销')
            history = conn.execute('SELECT * FROM history WHERE id=? AND item_id=?',
                                   (history_id, item_id)).fetchone()
            if not history:
                abort(404, '该物品没有这条历史')
            before = item_dict(current)
            if history['before_json'] is None:
                if not history['reason'].startswith('[agent] '):
                    abort(400, '仅支持撤销 agent 新建记录；其他记录请编辑状态')
                restored = {**before, 'condition': 'disposed'}
            else:
                restored = json.loads(history['before_json'])
            fields = validate_item(restored)
            assignments = ','.join(f'{key}=?' for key in fields)
            conn.execute(f'UPDATE items SET {assignments},updated_at=?,version=version+1 WHERE id=?',
                         (*fields.values(), now(), item_id))
            after = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone())
            conn.execute('INSERT INTO history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
                         (item_id, json.dumps(before), json.dumps(after),
                          text(f'{reason} (revert #{history_id})', 250), now()))
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'revert', item_id, digest, json.dumps(after), now()))
        return jsonify(after)

    @app.post('/api/agent/items/<item_id>/recognition')
    def agent_start_recognition(item_id):
        from recognition import MODEL
        payload = body()
        operation_id = identifier(payload.get('operation_id'))
        item_id = identifier(item_id)
        agent_reason(payload.get('reason', ''))
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = conn.execute('SELECT * FROM operations WHERE id=?', (operation_id,)).fetchone()
            if previous:
                if (previous['kind'], previous['item_id'], previous['payload_hash']) != ('recognition', item_id, digest):
                    abort(409, '操作编号已用于其他修改')
                return jsonify(json.loads(previous['result']))
            item = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
            if not item:
                abort(404, '物品不存在')
            if not json.loads(item['photos']):
                abort(400, '请先添加物品照片')
            existing = conn.execute("SELECT * FROM recognition_jobs WHERE item_id=? AND version=? AND status IN ('queued','running','ready') ORDER BY rowid DESC LIMIT 1",
                                    (item_id, item['version'])).fetchone()
            if existing:
                job = dict(existing)
            else:
                job = dict(id=operation_id, item_id=item_id, version=item['version'], photos=item['photos'],
                           status='queued', candidate=None, error=None, model=MODEL, created_at=now(), updated_at=now())
                conn.execute('INSERT INTO recognition_jobs VALUES(:id,:item_id,:version,:photos,:status,:candidate,:error,:model,:created_at,:updated_at)', job)
            job.pop('photos', None)
            job['candidate'] = json.loads(job['candidate']) if job['candidate'] else None
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'recognition', item_id, digest, json.dumps(job), now()))
        # The existing durable worker polls queued jobs, including those committed here.
        return jsonify(job), 202
