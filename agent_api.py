"""Additive HTTP endpoints for audited agent writes; existing API contracts stay intact."""
import hashlib
import json

from flask import abort, jsonify

from app import identifier, text
from operation_receipts import replay
from reservations import assert_item_edit, assert_item_revert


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

    @app.post('/api/agent/batches')
    def agent_collect_photos():
        payload = body()
        operation_id = identifier(payload.get('operation_id'))
        batch_id = identifier(payload.get('id'))
        agent_reason(payload.get('reason', ''))
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, 'agent_collect', batch_id, digest)
            if previous is not None:
                return jsonify(previous)
            result, created = app.create_batch_in_transaction(conn, payload)
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'agent_collect', batch_id, digest, json.dumps(result), now()))
        if created:
            app.wake_batches()
        return jsonify(result), 201 if created else 200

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
            previous = replay(conn, operation_id, 'agent_commit', batch_id, digest)
            if previous is not None:
                return jsonify(previous)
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
            fields_by_id = {}
            for row in rows:
                if row['id'] not in ids:
                    continue
                patch = changes.get(row['id'], {})
                if not isinstance(patch, dict) or set(patch) - allowed:
                    abort(400, '候选字段无效')
                fields = app.validate_batch_candidate(conn, {**row, **patch}, batch['photos'])
                fields_by_id[row['id']] = fields
                photos = json.loads(fields['photos'])
                row.update(fields, photos=photos, selected=True)
            app.commit_batch_rows(conn, [row for row in rows if row['id'] in ids], batch['existing_links'], fields_by_id, reason)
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
            previous = replay(conn, operation_id, 'revert', item_id, digest)
            if previous is not None:
                return jsonify(previous)
            current = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
            if not current:
                abort(404, '物品不存在')
            if payload.get('version') != current['version']:
                abort(409, '记录已被修改，请重新查看后撤销')
            history = conn.execute('SELECT * FROM history WHERE id=? AND item_id=?',
                                   (history_id, item_id)).fetchone()
            if not history:
                abort(404, '该物品没有这条历史')
            assert_item_revert(conn, current, history)
            before = item_dict(current)
            if history['before_json'] is None:
                if not history['reason'].startswith('[agent] '):
                    abort(400, '仅支持撤销 agent 新建记录；其他记录请编辑状态')
                restored = {**before, 'condition': 'disposed'}
            else:
                restored = json.loads(history['before_json'])
            fields = validate_item(restored)
            assert_item_edit(conn, current, fields)
            assignments = ','.join(f'{key}=?' for key in fields)
            conn.execute(f'UPDATE items SET {assignments},updated_at=?,version=version+1 WHERE id=?',
                         (*fields.values(), now(), item_id))
            after = item_dict(conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone())
            suffix = f' (revert #{history_id})'
            conn.execute('INSERT INTO history(item_id,before_json,after_json,reason,created_at) VALUES(?,?,?,?,?)',
                         (item_id, json.dumps(before), json.dumps(after),
                          reason[:250 - len(suffix)] + suffix, now()))
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'revert', item_id, digest, json.dumps(after), now()))
        return jsonify(after)

    @app.post('/api/agent/items/<item_id>/recognition')
    def agent_start_recognition(item_id):
        payload = body()
        operation_id = identifier(payload.get('operation_id'))
        item_id = identifier(item_id)
        agent_reason(payload.get('reason', ''))
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        conn = app.db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = replay(conn, operation_id, 'recognition', item_id, digest)
            if previous is not None:
                return jsonify(previous)
            job = app.enqueue_recognition_in_transaction(conn, item_id)
            job.pop('photos', None)
            job['candidate'] = json.loads(job['candidate']) if job['candidate'] else None
            conn.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                         (operation_id, 'recognition', item_id, digest, json.dumps(job), now()))
        app.wake_recognition()
        return jsonify(job), 202
